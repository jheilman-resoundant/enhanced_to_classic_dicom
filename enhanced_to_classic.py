'''
enh_to_classic.py

A script to convert multi-frame DICOM (aka "enhanced dicom") to single-frame DICOM (aka classic dicom)

'''

import os
import sys
import re
import argparse
import tempfile
import unicodedata
import pydicom
from remap_mr_tags import remap_enhanced_tags_to_classic_locations
from pydicom.encaps import encapsulate, generate_frames
from pydicom.uid import EnhancedMRImageStorage, MRImageStorage, generate_uid

from copy import deepcopy
from collections import Counter
from pathlib import Path



MIN_PY_VERSION = (3, 11)
if sys.version_info < MIN_PY_VERSION:
    sys.stderr.write(
        f"Python {MIN_PY_VERSION[0]}.{MIN_PY_VERSION[1]}+ required, "
    )
    sys.exit(1)

SUPPORTED_COMPRESSED_TYPES = {
    '1.2.840.10008.1.2.5',  # RLE
    *(f'1.2.840.10008.1.2.4.{suffix}' for suffix in
        (50, 51, 57, 70, 80, 81, 90, 91, 201, 202, 203)),
}

def convert_enhanced_mr_to_classic_mr(enhanced_dcm:pydicom.Dataset, used_uids:set[str]|None=None) -> list[pydicom.Dataset]:
    if is_enhanced_or_multiframe_mr(enhanced_dcm):
        classic_list = _enhanced_to_classic(enhanced_dcm, used_uids=used_uids)
        return classic_list
    if used_uids is not None and enhanced_dcm.get('SOPInstanceUID'):
        used_uids.add(enhanced_dcm.SOPInstanceUID)
    return [enhanced_dcm] # wasn't enhanced, give it back

def is_enhanced_or_multiframe_mr(dcm:pydicom.Dataset)->bool:
    """
    is_enhanced_or_multiframe_mr():
    Determines if dcm is an enhanced MR or multi-frame MR DICOM
    """
    has_pixeldata = bool(dcm.get("PixelData", b""))
    if not has_pixeldata:
        return False # don't bother if there is no pixeldata
    
    is_enhanced_mr = dcm.get("SOPClassUID") == EnhancedMRImageStorage
    is_mr = dcm.get("SOPClassUID") == MRImageStorage
    if not (is_enhanced_mr or is_mr):
        print("This tool only supports MR data")
        return False 

    is_multiframe = int(dcm.get('NumberOfFrames',0)) > 1
    has_perframseq = dcm.get('PerFrameFunctionalGroupsSequence')
    has_sharedseq  = dcm.get('SharedFunctionalGroupsSequence')
    return is_enhanced_mr or is_multiframe or has_perframseq or has_sharedseq


def _enhanced_to_classic(enh_dcm:pydicom.Dataset, used_uids:set[str]|None=None) -> list[pydicom.Dataset]:
    # Both paths produce frame bytes, without decoding compressed pixels.
    num_frames = int(enh_dcm.get('NumberOfFrames',0))
    if num_frames <= 0:
        raise ValueError('NumberOfFrames must be positive whole number')
    transfer_syntax = enh_dcm.file_meta.TransferSyntaxUID
    is_compressed = transfer_syntax.is_compressed
    if is_compressed:
        # Only independently encoded image frames; video syntaxes may depend
        # on other frames and cannot be split this way.

        if transfer_syntax not in SUPPORTED_COMPRESSED_TYPES:
            raise ValueError(f'Unsupported compressed transfer syntax: {transfer_syntax}')
        extended_offsets = None
        has_offsets = 'ExtendedOffsetTable' in enh_dcm
        has_lengths = 'ExtendedOffsetTableLengths' in enh_dcm
        if has_offsets != has_lengths:
            raise ValueError('Extended Offset Table and its lengths must both be present')
        if has_offsets:
            extended_offsets = (enh_dcm.ExtendedOffsetTable,
                                enh_dcm.ExtendedOffsetTableLengths)
        image_frames = list(generate_frames(
            enh_dcm.PixelData, number_of_frames=num_frames,
            extended_offsets=extended_offsets,
        ))
        pixeldata_vr = 'OB'
    else: # not compressed
        bits_allocated = int(enh_dcm.get('BitsAllocated', 0))
        if bits_allocated not in (8, 16) or int(enh_dcm.get('SamplesPerPixel', 1)) != 1:
            raise ValueError('Native frame splitting supports 8- or 16-bit monochrome pixels')
        pixeldata_vr = 'OB' if bits_allocated == 8 else 'OW'
        frame_size = enh_dcm.Rows * enh_dcm.Columns * (bits_allocated // 8)
        if frame_size <= 0:
            raise ValueError('Frame size must be positive')
        expected = frame_size * num_frames
        # An odd-length native value may have one trailing padding byte.
        if len(enh_dcm.PixelData) not in (expected, expected + expected % 2):
            raise ValueError(f'PixelData length ({len(enh_dcm.PixelData)}) != expected byte count ({expected})')
        image_frames = [enh_dcm.PixelData[k*frame_size:(k+1)*frame_size] for k in range(num_frames)]

    # reference enh dicom sequences
    shared_seq = enh_dcm.get('SharedFunctionalGroupsSequence',[])
    per_frame_seq = enh_dcm.get('PerFrameFunctionalGroupsSequence',[])

    # Consistency checks:
    if len(image_frames) != num_frames:
        raise ValueError(f'WARNING convert_dcm_enhanced_to_classic(): num_frames={num_frames} but {len(image_frames)} image frames extracted from PixelData')
    if len(per_frame_seq) != num_frames:
        raise ValueError(f'NumberOfFrames ({num_frames}) != PerFrameFunctionalGroupsSequence.VM ({len(per_frame_seq)})')

    # Preparing Base dataset.
    # We choose to start with a copy of the enhanced dicom, remove the shared and per-frame functional groups
    # Any value in the base dataset that is not present in the per-frame or shared groups will be left intact.
    # Removing certain tags from dcm_base
    dcm_base = pydicom.Dataset()
    try:
        dcm_base=deepcopy(enh_dcm)  
    except:
        print(f"could not deepcopy enhanced input, attempting to re-read from source file")
        dcm_base=pydicom.dcmread(enh_dcm.filename)  # read b/c deepcopy threw errors
    if dcm_base.get('filename',None) == None:
        print(f"WARNING - could not start base dicom from input, using default Dataset")
    for tag in ['PerFrameFunctionalGroupsSequence','SharedFunctionalGroupsSequence']:
        try:
            del dcm_base[tag]
        except Exception:
            pass

    # Drop the original payload and offsets before making per-frame copies.
    for keyword in ('PixelData', 'ExtendedOffsetTable', 'ExtendedOffsetTableLengths',
                    'EncapsulatedPixelDataValueTotalLength'):
        if keyword in dcm_base:
            del dcm_base[keyword]
    # base dataset defines: check or re-set these at the end of each classic, just in case.
    dcm_base.NumberOfFrames = 1
    dcm_base.SOPClassUID = MRImageStorage

    # Collect shared sequence elements separately from the base dataset.
    shared_dataset = pydicom.Dataset()
    if shared_seq:
        for shared_elem in shared_seq[0]:
            update_from_sequence(shared_dataset, shared_elem)

    #Creating classic DICOMs
    classic_datasets=[]
    for k, frame_entry in enumerate(per_frame_seq):
        per_frame_dataset = pydicom.Dataset()
        for frame_elem in frame_entry:
            update_from_sequence(per_frame_dataset, frame_elem)
        dcm_classic = deepcopy(dcm_base)

        # Combine functional groups: per-frame values overwrite shared values.
        frame_dataset = deepcopy(shared_dataset)
        update_from_sequence(frame_dataset, per_frame_dataset)

        # Remap the combined values, then overwrite the baseline.
        remap_enhanced_tags_to_classic_locations(frame_dataset)
        update_from_sequence(dcm_classic, frame_dataset)
        slicelocation_from_imageposition(dcm_classic)

        # add pixel data
        dcm_classic.PixelData = (
            encapsulate([image_frames[k]]) if is_compressed
            else image_frames[k]
        )
        dcm_classic['PixelData'].VR = pixeldata_vr
        dcm_classic['PixelData'].is_undefined_length = is_compressed
        dcm_classic.file_meta.MediaStorageSOPClassUID = dcm_classic.SOPClassUID

        classic_datasets.append(dcm_classic)

    # CLASSIC FILE CONSISTENCY
    # Ensure Instance number is unique
    instance_numbers = [dcm.get('InstanceNumber') for dcm in classic_datasets]
    if any(number in (None, '') for number in instance_numbers) or len(set(instance_numbers)) != len(instance_numbers):
        for instance_number, dcm in enumerate(classic_datasets, start=1):
            dcm.InstanceNumber = instance_number
    # ensure SOPInstanceUID is unique
    uid_counts = Counter(dcm.get('SOPInstanceUID') for dcm in classic_datasets)
    replace_all_uids = len(uid_counts) != len(classic_datasets)
    if used_uids is None:
        used_uids = set()
    reserved_uids = used_uids | {uid for uid in uid_counts if uid}
    for dcm in classic_datasets:
        uid = dcm.get('SOPInstanceUID')
        if not uid or replace_all_uids or uid in used_uids:
            series_uid = dcm.get('SeriesInstanceUID')
            uid = f'{series_uid}.{dcm.InstanceNumber}' if series_uid else ''
            if not uid or len(uid) > 60 or uid in reserved_uids:
                uid = generate_uid()
                while uid in reserved_uids:
                    uid = generate_uid()
            dcm.SOPInstanceUID = uid
        used_uids.add(uid)
        reserved_uids.add(uid)
        dcm.file_meta.MediaStorageSOPInstanceUID = uid
        if dcm.get('NumberOfFrames') != 1:
            raise ValueError('Classic MR NumberOfFrames must be 1')
        if dcm.get('SOPClassUID') != MRImageStorage:
            raise ValueError('Classic MR SOPClassUID must be MRImageStorage')
    
    return classic_datasets

# def acqution_date_and_time(dcm_classic):
#     acquisition_datetime = getattr(dcm_classic, "AcquisitionDateTime", None)
#     if acquisition_datetime:
#         acquisition_datetime = str(acquisition_datetime)
#         if len(acquisition_datetime) >= 8:
#             dcm_classic.AcquisitionDate = acquisition_datetime[:8]
#             acquisition_time = acquisition_datetime[8:]
#             if acquisition_time:
#                 dcm_classic.AcquisitionTime = acquisition_time

def update_from_sequence(dcm_out:pydicom.Dataset, data_in, shared_dataset:pydicom.Dataset|None=None):
    ''' this function is intended to copy contents of a per-frame or shared sequence:
    call it with the elements inside one of these sequences.
    If it is a sub-sequence, it will discard the sequence wrapper.

    Shared elements are copied first, so data_in takes precedence.
    '''
    if shared_dataset is not None:
        update_from_sequence(dcm_out, shared_dataset)

    # Normalize elements into a local Dataset; unwrap one sequence level.
    if isinstance(data_in, pydicom.DataElement):
        source = pydicom.Dataset()
        if data_in.VR == "SQ":
            for item in data_in.value:
                if isinstance(item, pydicom.DataElement):
                    source.add(item)
                elif isinstance(item, pydicom.Dataset):
                    for elem in item:
                        source.add(elem)
                else:
                    raise TypeError(f"Unexpected SQ item type: {type(item)}")
        else:
            source.add(data_in)
    elif isinstance(data_in, pydicom.Dataset):
        source = data_in
    else:
        print(f"Unsupported input type not copied: {type(data_in)}")
        return

    for elem in source:
        dcm_out.add(deepcopy(elem))
            


# def generate_new_series_uid(uid:str)->str:
#     """
#     generate_new_series_uid():
#     Returns uid.1 if there is space, otherwise returns a new random uid
#     """
#     if isinstance(uid,str) and (len(uid)<=62):
#         return f'{uid}.1'
#     return pydicom.uid.generate_uid()

# def generate_new_sop_uid(uid:str,instance_number:int)->str:
#     """
#     generate_new_sop_uid():
#     Returns uid.instance_number if there is space, otherwise returns a new random uid
#     """
#     if isinstance(uid,str) and (len(uid)<=(63-len(str(instance_number)))):
#         return f'{uid}.{instance_number}'
#     return pydicom.uid.generate_uid()




def slicelocation_from_imageposition(ds:pydicom.Dataset, force_update=True):
    ''' Set SliceLocation of ds if image position and orienatation are standard planar'''
    if ds.get("SliceLocation") != None and not force_update:
        return
    ipp = ds.get("ImagePositionPatient")
    iop = ds.get("ImageOrientationPatient")
    if (ipp) and (not iop):
        print("Missing image orientation, forcing axial view")  # HACK
        ds.SliceLocation = ipp[2]
        ds.ImageOrientationPatient = [1,0,0,0,1,0]
        return
    if (not ipp) or (not iop):
        return

    # Use N = normalize(U x V), where U=iop[:2] and V=iop[3:] to find normal to image plane
    # Orientation is largest value; on a tie for largest, pick the first
    ux, uy, uz, vx, vy, vz = iop
    normal = (abs(uy * vz - uz * vy),
              abs(uz * vx - ux * vz),
              abs(ux * vy - uy * vx))
    if not any(normal):
        print("Could not determine image orientation, forcing axial")  # HACK
        ds.SliceLocation = ipp[2]
        return
    ds.SliceLocation = ipp[max(range(3), key=normal.__getitem__)]
    return


def save_classic(classic_dcm:list[pydicom.Dataset], output_folder:str|Path, overwrite:bool=False)->list[str]:
    """
    save_classic():
    Saves a list of dicom files (ostensibly classic)
    Returns paths of files written. Existing files are skipped unless overwrite=True.
    Saves as IM#####.dcm using the instance number, padded to at least five digits.
    """
    # test create output directory
    output_folder = Path(output_folder)
    
    #Saving classic DICOMs
    new_file_paths=[]
    for dcm in classic_dcm:
        output_filename = f"IM{int(dcm.get('InstanceNumber',0)):05d}"
        file_path_out = output_folder / Path(f'{output_filename}.dcm')
        # file_path_out = Path(sanitize_path(str(file_path_out)))
        try:
            file_path_out.parent.mkdir(parents=True, exist_ok=True)
        except:
            raise RuntimeError(f"Cannot create output folder {output_folder}")
        if not overwrite and file_path_out.exists():
            print(f"Skipping existing file {file_path_out}")
            continue
        temporary_path = None
        try:
            # Keep the temporary file on the destination filesystem so publication
            # can be atomic. Close it before renaming on Windows.
            with tempfile.NamedTemporaryFile(
                mode='wb', dir=file_path_out.parent, prefix='.dicom-',
                suffix='.tmp', delete=False,
            ) as output_file:
                temporary_path = Path(output_file.name)
                action = "Overwriting" if overwrite and file_path_out.exists() else "Saving"
                print(f"{action} {file_path_out}")
                dcm.save_as(output_file)
            try:
                if overwrite:
                    os.replace(temporary_path, file_path_out)
                elif os.name == 'nt':
                    # Windows rename refuses to replace an existing destination.
                    os.rename(temporary_path, file_path_out)
                else:
                    # POSIX rename overwrites; linking publishes without replacement.
                    os.link(temporary_path, file_path_out)
            except FileExistsError:
                if overwrite:
                    raise
                print(f"Skipping existing file {file_path_out}")
                continue
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        new_file_paths.append(file_path_out)
    return new_file_paths


_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

def sanitize_path_component(
    name: str,
    replacement: str = "_",
    for_windows: bool = True,
    for_posix: bool = True,
    max_length: int = 255,
) -> str:
    """
    Sanitize a single path component (file or directory name) so it is safe on
    both Windows and POSIX systems by default.

    - Replaces spaces and characters illegal on Windows and POSIX with `replacement`
    - Removes control characters
    - Trims trailing spaces and dots (Windows restriction)
    - Avoids Windows reserved names by appending an underscore
    - Collapses multiple replacement chars into one
    """
    if not name:
        return replacement or "_"

    # Normalize unicode to a common form
    name = unicodedata.normalize("NFKC", name)

    illegal_chars = {" "}
    if for_windows:
        illegal_chars.update('<>:"/\\|?*')
    if for_posix:
        illegal_chars.add("/")  # not allowed inside a single component

    # Always disallow null byte
    illegal_chars.add("\0")

    def _sanitize_char(ch: str) -> str:
        # Control chars (0-31 and 127) are not allowed on Windows
        if ord(ch) < 32 or ord(ch) == 127:
            return replacement
        if ch in illegal_chars:
            return replacement
        return ch

    sanitized = "".join(_sanitize_char(ch) for ch in name)

    # Collapse multiple replacement characters
    if replacement:
        sanitized = re.sub(re.escape(replacement) + r"+", replacement, sanitized)

    # Strip leading/trailing whitespace
    sanitized = sanitized.strip()

    # Windows: no trailing space or dot
    if for_windows:
        sanitized = sanitized.rstrip(" .")

    # Don't allow an empty name
    if not sanitized:
        sanitized = replacement or "_"

    # Avoid reserved names on Windows (case-insensitive, without extension)
    if for_windows:
        base, ext = os.path.splitext(sanitized)
        if base.upper() in _WINDOWS_RESERVED_NAMES:
            sanitized = f"{sanitized}_"

    # Enforce max length (typical filesystem limit per component)
    if max_length is not None and max_length > 0:
        sanitized = sanitized[:max_length]

    return sanitized


def sanitize_path(
    path: str|Path,
    replacement: str = "_",
    for_windows: bool = True,
    for_posix: bool = True,
    max_component_length: int = 255,
) -> str:
    """
    Sanitize an entire relative/absolute path, cleaning each component so that
    none contain characters illegal on Windows or POSIX (by default).

    - Keeps path structure but cleans each part between separators.
    - Rebuilds the path using the current platform's os.sep.
        (Windows accepts both '\\' and '/'; Linux/macOS use '/'.)
    """
    path = os.fspath(path)
    if not path:
        return sanitize_path_component(
            "",
            replacement,
            for_windows,
            for_posix,
            max_component_length,
        )

    drive = ""
    rest = path

    # Handle Windows drive letter, if present (e.g. C:\foo\bar)
    if len(rest) >= 2 and rest[1] == ":":
        drive, rest = rest[:2], rest[2:]

    # Split on both types of separators
    parts = re.split(r"[\\/]+", rest)

    sanitized_parts = [
        sanitize_path_component(
            part,
            replacement=replacement,
            for_windows=for_windows,
            for_posix=for_posix,
            max_length=max_component_length,
        )
        for part in parts
        if part != ""  # avoid empty segments from // or leading/trailing slashes
    ]

    # Reconstruct the path using os.sep for the current platform
    sep = os.sep
    sanitized = sep.join(sanitized_parts)

    # Reattach drive if any
    if drive:
        sanitized = drive + sep + sanitized

    # Preserve UNC prefixes separately from a single absolute-path separator.
    if not drive:
        if path.startswith(("\\\\", "//")):
            sanitized = sep * 2 + sanitized
        elif path.startswith(("/", "\\")):
            sanitized = sep + sanitized

    return sanitized

def main(input_arg:str|Path, recursive:bool = False, overwrite:bool = False):
    if os.path.isfile(input_arg):
        print(f"Converting enhanced file to classic: {input_arg}")
        file_list = [Path(input_arg)]
        src_dir = Path(input_arg).parent
        output_dir = Path(f"{os.path.dirname(input_arg)}_classic_dicom")
    else:
        print(f"Creating classic DICOM from all enhanced files in directory {input_arg}")
        print(f"  Recursive scan is {recursive}")
        src_dir = Path(input_arg)
        output_dir = Path(f"{input_arg}_classic_dicom")
        paths = src_dir.rglob('*') if recursive else src_dir.iterdir()
        file_list = [p for p in paths if p.is_file()]

    print(f"Outputs will be saved to {output_dir}")
    print(f"Attempting to convert {len(file_list)} files...")
    output_dir.mkdir(exist_ok=True)
    used_uids = set()
    for enh_file in file_list:
        try:
            enh_dcm = pydicom.dcmread(enh_file)
        except:
            continue # quietly continue if not a DICOM
        try:
            if 'PixelData' not in enh_dcm:
                continue
            classic_files = convert_enhanced_mr_to_classic_mr(enh_dcm, used_uids=used_uids)

            print(f'Saving {enh_file} as {len(classic_files)} classic DICOMs')
            ehn_file_output_dir = output_dir / enh_file.parent.relative_to(src_dir)
            print(f'   output directory {ehn_file_output_dir}')
            save_classic(classic_files, ehn_file_output_dir, overwrite=overwrite)
        except Exception as e: 
            print(f"ERROR converting and saving {enh_file}: {e}")
            print(
                f"ERROR converting {enh_file}: {type(e).__name__}: {e}",
                file=sys.stderr,
            )
            continue

if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description="Convert enhanced DICOM files to classic DICOM files.",
        add_help=False,
    )
    parser.add_argument("input_arg", type=Path)
    parser.add_argument("--help", action="help", help="Show this help message and exit.")
    parser.add_argument(
        "-r", "--recursive", action="store_true",
        help="Recurse into sub-directories for dicom files.")
    parser.add_argument(
        "-o", "--overwrite", action="store_true", 
        help="Overwrite existing output files (default: skip).")
    args = parser.parse_args()
    main(args.input_arg, args.recursive, overwrite=args.overwrite)


