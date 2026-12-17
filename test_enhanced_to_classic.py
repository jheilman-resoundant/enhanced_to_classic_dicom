import tempfile
import unittest
from io import BytesIO
from unittest.mock import PropertyMock, patch
from pathlib import Path

import pydicom
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.encaps import encapsulate, encapsulate_extended, generate_frames
from pydicom.uid import EnhancedMRImageStorage, ExplicitVRLittleEndian, JPEGLosslessSV1

from enhanced_to_classic import (
    convert_enhanced_mr_to_classic_mr as convert_dicom_enhanced_to_classic,
    save_classic,
)


class InstanceNumberTests(unittest.TestCase):
    def make_enhanced(self, frame_numbers=None, instance_number=1):
        ds = Dataset()
        ds.filename = 'synthetic.dcm'
        ds.file_meta = FileMetaDataset()
        ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.file_meta.MediaStorageSOPClassUID = EnhancedMRImageStorage
        ds.file_meta.MediaStorageSOPInstanceUID = '1.2.3.4'
        ds.SOPClassUID = EnhancedMRImageStorage
        ds.SOPInstanceUID = '1.2.3.4'
        ds.SeriesInstanceUID = '1.2.3'
        ds.SeriesNumber = 1
        ds.SeriesDescription = 'Test'
        ds.Rows = 1
        ds.Columns = 1
        ds.BitsAllocated = 16
        ds.NumberOfFrames = 3
        ds.PixelData = b'\x01\x00\x02\x00\x03\x00'
        if instance_number is not None:
            ds.InstanceNumber = instance_number
        ds.SharedFunctionalGroupsSequence = [Dataset()]
        ds.PerFrameFunctionalGroupsSequence = []
        for number in frame_numbers if frame_numbers is not None else [None] * 3:
            frame = Dataset()
            if number is not None:
                content = Dataset()
                content.InstanceNumber = number
                frame.FrameContentSequence = [content]
            ds.PerFrameFunctionalGroupsSequence.append(frame)
        return ds

    def test_inherited_duplicates_save_as_distinct_files(self):
        enhanced = self.make_enhanced()
        classic = convert_dicom_enhanced_to_classic(enhanced)
        self.assertEqual([ds.InstanceNumber for ds in classic], [1, 2, 3])
        self.assertEqual(enhanced.InstanceNumber, 1)
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as output:
            paths = save_classic(classic, output)
            self.assertEqual([Path(path).name for path in paths],
                             [f'IM{ds.InstanceNumber:05d}.dcm' for ds in classic])
            self.assertEqual(len(list(Path(output).rglob('*.dcm'))), 3)
            for number, path in enumerate(paths, start=1):
                saved = pydicom.dcmread(path, force=True)
                self.assertEqual(saved.InstanceNumber, number)
                self.assertEqual(saved.PixelData, bytes([number, 0]))

    def test_uids_are_unique_across_input_files(self):
        used_uids = set()
        first = self.make_enhanced()
        second = self.make_enhanced()
        second.SOPInstanceUID = '1.2.3.5'
        outputs = convert_dicom_enhanced_to_classic(first, used_uids=used_uids)
        outputs += convert_dicom_enhanced_to_classic(second, used_uids=used_uids)
        self.assertEqual(len({ds.SOPInstanceUID for ds in outputs}), 6)
        self.assertEqual(used_uids, {ds.SOPInstanceUID for ds in outputs})
        for ds in outputs:
            self.assertEqual(ds.file_meta.MediaStorageSOPInstanceUID, ds.SOPInstanceUID)

    def test_retained_uid_is_registered_and_later_collision_replaced(self):
        used_uids = set()
        ds = self.make_enhanced([None])
        ds.NumberOfFrames = 1
        ds.PixelData = b'\x01\x00'
        first = convert_dicom_enhanced_to_classic(ds, used_uids=used_uids)[0]
        self.assertEqual(first.SOPInstanceUID, ds.SOPInstanceUID)
        self.assertIn(first.SOPInstanceUID, used_uids)
        second = convert_dicom_enhanced_to_classic(ds, used_uids=used_uids)[0]
        self.assertNotEqual(first.SOPInstanceUID, second.SOPInstanceUID)

    def test_save_skips_existing_file_unless_overwrite_enabled(self):
        classic = convert_dicom_enhanced_to_classic(self.make_enhanced())[:1]
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as output:
            path = Path(output) / f'IM{classic[0].InstanceNumber:05d}.dcm'
            path.write_bytes(b'existing content')
            self.assertEqual(save_classic(classic, output), [])
            self.assertEqual(path.read_bytes(), b'existing content')
            self.assertEqual(save_classic(classic, output, overwrite=True), [path])
            saved = pydicom.dcmread(path, force=True)
            self.assertEqual(saved.SOPInstanceUID, classic[0].SOPInstanceUID)
            self.assertEqual(saved.PixelData, classic[0].PixelData)

    def test_failed_save_preserves_destination_and_removes_temporary_file(self):
        classic = convert_dicom_enhanced_to_classic(self.make_enhanced())[:1]
        def fail_after_writing(output_file):
            output_file.write(b'partial output')
            raise OSError('simulated write failure')

        for existing in (False, True):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory(dir=Path(__file__).parent) as output:
                path = Path(output) / f'IM{classic[0].InstanceNumber:05d}.dcm'
                if existing:
                    path.write_bytes(b'original content')
                with patch.object(classic[0], 'save_as', side_effect=fail_after_writing):
                    with self.assertRaisesRegex(OSError, 'simulated write failure'):
                        save_classic(classic, output, overwrite=existing)
                if existing:
                    self.assertEqual(path.read_bytes(), b'original content')
                else:
                    self.assertFalse(path.exists())
                self.assertEqual(list(Path(output).glob('.dicom-*.tmp')), [])

    def test_save_does_not_replace_file_created_during_serialization(self):
        classic = convert_dicom_enhanced_to_classic(self.make_enhanced())[:1]
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as output:
            path = Path(output) / f'IM{classic[0].InstanceNumber:05d}.dcm'
            def competing_save(output_file):
                output_file.write(b'new output')
                path.write_bytes(b'competing output')
            with patch.object(classic[0], 'save_as', side_effect=competing_save):
                self.assertEqual(save_classic(classic, output), [])
            self.assertEqual(path.read_bytes(), b'competing output')
            self.assertEqual(list(Path(output).glob('.dicom-*.tmp')), [])

    def test_partial_duplicates_renumber_entire_set(self):
        classic = convert_dicom_enhanced_to_classic(self.make_enhanced([2, 2, 1]))
        self.assertEqual([ds.InstanceNumber for ds in classic], [1, 2, 3])

    def test_unique_per_frame_numbers_are_preserved(self):
        classic = convert_dicom_enhanced_to_classic(self.make_enhanced([7, 3, 9]))
        self.assertEqual([ds.InstanceNumber for ds in classic], [7, 3, 9])

    def test_missing_or_empty_numbers_are_renumbered(self):
        for numbers in ([None, None, None], [5, None, 7], [5, '', 7]):
            with self.subTest(numbers=numbers):
                classic = convert_dicom_enhanced_to_classic(
                    self.make_enhanced(numbers, instance_number=None))
                self.assertEqual([ds.InstanceNumber for ds in classic], [1, 2, 3])


class CompressedFrameTests(unittest.TestCase):
    def make_compressed(self, frames, **kwargs):
        ds = InstanceNumberTests().make_enhanced()
        ds.NumberOfFrames = len(frames)
        ds.PerFrameFunctionalGroupsSequence = [Dataset() for _ in frames]
        ds.file_meta.TransferSyntaxUID = JPEGLosslessSV1
        # Deliberately synthetic codestreams: test encapsulation without codecs.
        ds.PixelData = encapsulate(frames, **kwargs)
        ds['PixelData'].is_undefined_length = True
        return ds

    def test_fragmented_frames_survive_file_roundtrip_without_decoding(self):
        frames = [b'frame-one-contents', b'frame-two-longer-contents']
        ds = self.make_compressed(frames, fragments_per_frame=2)
        original = ds.PixelData
        expected = list(generate_frames(original, number_of_frames=2))
        with patch.object(Dataset, 'pixel_array', new_callable=PropertyMock,
                          side_effect=AssertionError('Must not decode pixels')):
            outputs = convert_dicom_enhanced_to_classic(ds)
            for output, frame in zip(outputs, expected):
                self.assertEqual(output.file_meta.TransferSyntaxUID, JPEGLosslessSV1)
                self.assertEqual(output['PixelData'].VR, 'OB')
                self.assertTrue(output['PixelData'].is_undefined_length)
                stream = BytesIO()
                pydicom.dcmwrite(stream, output, enforce_file_format=True)
                stream.seek(0)
                saved = pydicom.dcmread(stream)
                self.assertEqual(list(generate_frames(saved.PixelData, number_of_frames=1)), [frame])
                self.assertEqual(saved.file_meta.TransferSyntaxUID, JPEGLosslessSV1)
        self.assertEqual(ds.PixelData, original)

    def test_extended_offsets_are_used_and_removed_from_outputs(self):
        frames = [b'first-frame!', b'second-frame']
        ds = self.make_compressed(frames)
        ds.PixelData, ds.ExtendedOffsetTable, ds.ExtendedOffsetTableLengths = encapsulate_extended(frames)
        ds.EncapsulatedPixelDataValueTotalLength = len(ds.PixelData)
        outputs = convert_dicom_enhanced_to_classic(ds)
        for output, frame in zip(outputs, frames):
            self.assertEqual(list(generate_frames(output.PixelData)), [frame])
            for keyword in ('ExtendedOffsetTable', 'ExtendedOffsetTableLengths',
                            'EncapsulatedPixelDataValueTotalLength'):
                self.assertNotIn(keyword, output)
                self.assertIn(keyword, ds)

    def test_empty_basic_offset_table_and_single_frame(self):
        for frames in ([b'only-frame'], [b'first-one!', b'second-one']):
            with self.subTest(count=len(frames)):
                outputs = convert_dicom_enhanced_to_classic(
                    self.make_compressed(frames, has_bot=False))
                self.assertEqual(len(outputs), len(frames))
                for output, frame in zip(outputs, frames):
                    self.assertEqual(list(generate_frames(output.PixelData)), [frame])

    def test_frame_count_mismatch_is_rejected(self):
        ds = self.make_compressed([b'first-one!', b'second-one'])
        ds.NumberOfFrames = 3
        with self.assertRaisesRegex(ValueError, 'image frames extracted'):
            convert_dicom_enhanced_to_classic(ds)

    def test_incomplete_extended_offsets_are_rejected(self):
        ds = self.make_compressed([b'only-frame'])
        ds.ExtendedOffsetTable = b'\x00' * 8
        with self.assertRaisesRegex(ValueError, 'must both be present'):
            convert_dicom_enhanced_to_classic(ds)

    def test_video_transfer_syntax_is_rejected(self):
        ds = self.make_compressed([b'only-frame'])
        ds.file_meta.TransferSyntaxUID = '1.2.840.10008.1.2.4.100'
        with self.assertRaisesRegex(ValueError, 'Unsupported compressed transfer syntax'):
            convert_dicom_enhanced_to_classic(ds)

    def test_native_padding_is_not_an_extra_frame(self):
        ds = InstanceNumberTests().make_enhanced()
        ds.BitsAllocated = 8
        ds.PixelData = b'\x01\x02\x03\x00'
        outputs = convert_dicom_enhanced_to_classic(ds)
        self.assertEqual([output.PixelData for output in outputs], [b'\x01', b'\x02', b'\x03'])
        for output in outputs:
            self.assertFalse(output['PixelData'].is_undefined_length)
            self.assertEqual(output['PixelData'].VR, 'OB')
            self.assertEqual(output.file_meta.TransferSyntaxUID, ExplicitVRLittleEndian)


if __name__ == '__main__':
    unittest.main()
