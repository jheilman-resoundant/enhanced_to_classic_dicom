# enhanced_to_classic_dicom
A simply python script to convert multi-frame (enhanced) dicom to single-frame (classic) files.

## Usage:

Requires python >= 3.11

Install:

python -m pip install -r requirements.txt

Convert a single file:

python enhanced_to_classic.py <path_to_enhanced_dicom_file>

Convert a directory of files:

python enhanced_to_classic.py <path_to_directory_with_enhanced_dicom>

Files are saved as `IM#####.dcm` using the instance number (for example, `IM00001.dcm`).
Inputs with matching instance numbers in the same output folder share a filename.
Use `--help` to display CLI help.
Existing output files are skipped by default; add `--overwrite` to replace them.
Output SOP instance UIDs are tracked across all input files in each CLI run.


## Theory:

Creates a classic dicom file by making a copy of the enhanced input, then copying the contents of 
Shared Functional Group Sequence and Per-Frame Functional Group sequences into the dataset,
and then streaming in one frame of pixel data.


## Tag remapping

After splitting frames, `remap_mr_tags.py` copies enhanced MR values from the
enhaced dataset into classic tag locations. Source tags are retained in the target.

There is a heirarchy of source information tags:
Per-Frame group > Shared group > Base Dataset.

Any tag existing in per frame or shared group sequences will overwrite the value in the base 
dataset.  Tags that may collide in the Per-frame and shared group will prefer the per-frame
value.

Any existing classical tag in the per-frame or shared group will not be overwritten by an
enhanced tag that is similar.  A good example of EchoTime: if it is absent, EffectiveEchoTime
will be copied from enhanced.  But if it is present in the per-frame or shared group, it will
be retained.


The table uses DICOM keywords. Unless stated otherwise, a destination is filled
only when it is absent; an existing destination, including an empty one, is preserved.

| Enhanced source | Classic destination | Rule |
| --- | --- | --- |
| `EffectiveEchoTime` | `EchoTime` | Copy if absent |
| `TransmitterFrequency` | `ImagingFrequency` | Copy if absent |
| `ResonantNucleus` | `ImagedNucleus` | Copy if absent |
| `PulseSequenceName` | `SequenceName` | Copy if absent |
| `SpecificAbsorptionRateValue` | `SAR` | Copy if absent |
| `GradientOutput` | `dBdt` | Copy if absent |
| `FrameAcquisitionNumber` | `AcquisitionNumber` | Copy if absent |
| `TemporalPositionIndex` | `TemporalPositionIdentifier` | Copy if absent |
| `MRAcquisitionPhaseEncodingStepsOutOfPlane` | `NumberOfSlices` | Copy if absent |
| `FrameType` | `ImageType` | Copy if absent; otherwise append source values to existing values |
| `FrameLaterality` | `ImageLaterality`, `Laterality` | Fill each destination independently if absent |

For `FrameType` merging, two lists are concatenated without deduplication; two
strings are concatenated without a separator. Mixed types and numeric VRs are
not merged.

Some destinations require additional logic:

| Destination | Sources and conversion |
| --- | --- |
| `AcquisitionDate`, `AcquisitionTime` | Use `AcquisitionDateTime` if present, otherwise `FrameAcquisitionDateTime`. The first eight characters become the date; the remaining characters become the time, with any `+` or `-` timezone suffix removed. Existing date/time values are overwritten. |
| `AcquisitionMatrix` | Use `MRAcquisitionFrequencyEncodingSteps` (F), `MRAcquisitionPhaseEncodingStepsInPlane` (P), and `InPlanePhaseEncodingDirection`. For `ROW`, write `[0, F, P, 0]`; for `COL` or `COLUMN`, write `[F, 0, 0, P]`. The order is frequency rows, frequency columns, phase rows, phase columns. Missing step counts default to zero; both counts must be integers from 0 through 65535. Other directions or invalid counts leave the matrix unset. An existing matrix is preserved. |
| `EchoTrainLength` | Use nonzero `RFEchoTrainLength`, otherwise nonzero `GradientEchoTrainLength`. If both are nonzero, use the RF value and print a warning. If both are zero or missing, leave unset. An existing value is preserved. |

The optional `opt_ds` argument is read-only. For copy-if-absent rules,
`AcquisitionMatrix`, and `EchoTrainLength`, a destination in either dataset
prevents replacement. For merging, the existing destination in `ds` takes
precedence over `opt_ds`. Matrix and echo-train inputs fall back to `opt_ds`
when absent from `ds`; simple-remap and date/time sources come only from `ds`.

Cardiac timing/rejection and contrast bolus sequence mappings are not implemented:
`NominalCardiacTriggerDelayTime` / `ActualCardiacTriggerDelayTime` to `TriggerTime`,
`CardiacRRIntervalSpecified` / `RRIntervalTimeNominal` to `NominalInterval`,
`CardiacBeatRejectionTechnique` to `BeatRejectionFlag` / `PVCRejection`, and
the contrast bolus agent, administration route, and ingredient code sequences to
`ContrastBolusAgent`, `ContrastBolusRoute`, and `ContrastBolusIngredient`.
These currently produce no remapping warning.

## Notes:

- Outputs are stored in <input_directory>_classic_dicoms
- Compressed JPEG, JPEG-LS, JPEG 2000 (including HTJ2K), and RLE image frames
  are extracted and re-encapsulated without decompression or recompression.
  The input transfer syntax is preserved; no pixel decoder packages are needed.
  Video and other unsupported compressed transfer syntaxes are rejected.
- Native frame splitting supports 8- and 16-bit monochrome pixels.
- Requires pydicom 3.0 or later. Encoded payloads are preserved, not validated
  by a compression decoder.
