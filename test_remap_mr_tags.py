import unittest
from copy import deepcopy

from pydicom import Dataset

from remap_mr_tags import remap_enhanced_tags_to_classic_locations


class AcquisitionMatrixTests(unittest.TestCase):
    def make_dataset(self, direction='ROW'):
        ds = Dataset()
        ds.MRAcquisitionFrequencyEncodingSteps = 256
        ds.MRAcquisitionPhaseEncodingStepsInPlane = 128
        ds.InPlanePhaseEncodingDirection = direction
        return ds

    def test_phase_directions(self):
        for direction, expected in (
            ('ROW', [0, 256, 128, 0]),
            ('COL', [256, 0, 0, 128]),
            ('COLUMN', [256, 0, 0, 128]),
        ):
            with self.subTest(direction=direction):
                ds = self.make_dataset(direction)
                remap_enhanced_tags_to_classic_locations(ds)
                self.assertEqual(list(ds.AcquisitionMatrix), expected)

    def test_existing_matrix_in_either_dataset_is_preserved(self):
        for optional in (False, True):
            for matrix in ([64, 0, 0, 32], None):
                with self.subTest(optional=optional, matrix=matrix):
                    ds, opt_ds = self.make_dataset(), Dataset()
                    target = opt_ds if optional else ds
                    target.AcquisitionMatrix = matrix
                    before = deepcopy(target['AcquisitionMatrix'])
                    remap_enhanced_tags_to_classic_locations(ds, opt_ds)
                    self.assertEqual(target['AcquisitionMatrix'], before)
                    if optional:
                        self.assertNotIn('AcquisitionMatrix', ds)

    def test_optional_inputs_and_primary_precedence(self):
        opt_ds = self.make_dataset('COLUMN')
        before = deepcopy(opt_ds)
        ds = Dataset()
        ds.MRAcquisitionPhaseEncodingStepsInPlane = 96
        ds.InPlanePhaseEncodingDirection = 'ROW'
        remap_enhanced_tags_to_classic_locations(ds, opt_ds)
        self.assertEqual(list(ds.AcquisitionMatrix), [0, 256, 96, 0])
        self.assertEqual(opt_ds, before)

    def test_missing_or_unsupported_inputs_leave_matrix_unset(self):
        for keyword, value in (
            ('InPlanePhaseEncodingDirection', 'OTHER'),
            ('InPlanePhaseEncodingDirection', None),
            ('MRAcquisitionFrequencyEncodingSteps', None),
            ('MRAcquisitionPhaseEncodingStepsInPlane', None),
            ('MRAcquisitionFrequencyEncodingSteps', 0),
            ('MRAcquisitionFrequencyEncodingSteps', 65536),
        ):
            with self.subTest(keyword=keyword, value=value):
                ds = self.make_dataset()
                if value is None:
                    del ds[keyword]
                else:
                    setattr(ds, keyword, value)
                remap_enhanced_tags_to_classic_locations(ds)
                self.assertNotIn('AcquisitionMatrix', ds)


if __name__ == '__main__':
    unittest.main()
