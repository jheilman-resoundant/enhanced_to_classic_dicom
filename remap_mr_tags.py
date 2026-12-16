from enum import Enum, auto

import pydicom
import pydicom.multival


class remap_action(Enum):
    skip = auto()
    overwrite = auto()
    merge = auto()


def remap_enhanced_tags_to_classic_locations(ds:pydicom.Dataset, opt_ds:pydicom.Dataset|None=None):
    ''' Enhance MR storage introduced a number of refining tags.
    For example "EffectiveEchoTime" (0018,9082) 'replaces' EchoTime
    (0018,0081).  To be truely classic, we ham-fistedly slam
    these values into their legacy locations.

    Note that this operates on a single dataset: run the split from enh to classic
    on each frame before running this; it will copy values from the base level tags
    (even though they may not belong outside their sequences) to their classic locations

    Simple remaps write to ds. Existing destinations in ds or opt_ds are
    preserved for remap_action.skip, replaced for overwrite, and concatenated
    for merge (lists or strings only, excluding numeric VRs such as DS and IS).
    opt_ds is read-only; ds takes precedence when both contain the destination.
    '''

    if opt_ds is None:
        opt_ds = pydicom.Dataset()

    # Simple remaps will take the prescribed action
    # .skip if destination exists in ds or opt_ds
    # .overwrite destination with source, unconditionally
    # .merge source into destination (text and lists only)

    simple_remap_list = [
        ('EffectiveEchoTime', 'EchoTime', remap_action.skip), # MR Echo Sequence
        ('TransmitterFrequency', 'ImagingFrequency', remap_action.skip), # Imaging Modifier Sequence
        ('ResonantNucleus', 'ImagedNucleus', remap_action.skip),
        ('PulseSequenceName', 'SequenceName', remap_action.skip),
        ('SpecificAbsorptionRateValue', 'SAR', remap_action.skip),
        ('GradientOutput', 'dBdt', remap_action.skip),
        ('FrameAcquisitionNumber', 'AcquisitionNumber', remap_action.skip),
        ('TemporalPositionIndex', 'TemporalPositionIdentifier', remap_action.skip),
        ('MRAcquisitionPhaseEncodingStepsOutOfPlane', 'NumberOfSlices', remap_action.skip),
        ('FrameType', 'ImageType', remap_action.merge),
        ('FrameLaterality', 'ImageLaterality', remap_action.skip), # see also series-level Laterality
        ('FrameLaterality', 'Laterality', remap_action.skip), 
    ]
    for source, destination, action in simple_remap_list:
        if source in ds:
            destination_exists = destination in ds or destination in opt_ds
            if destination_exists and action is remap_action.skip:
                continue
            source_value = getattr(ds, source)
            if action is remap_action.merge and destination_exists:
                destination_ds = ds if destination in ds else opt_ds
                destination_value = getattr(destination_ds, destination)
                # do not merge number values
                numeric_vrs = {'DS', 'IS', 'FL', 'FD', 'SL', 'SS', 'SV', 'UL', 'US', 'UV'}
                if ds[source].VR in numeric_vrs or destination_ds[destination].VR in numeric_vrs:
                    continue
                list_types = (list, pydicom.multival.MultiValue)
                if isinstance(destination_value, list_types) and isinstance(source_value, list_types):
                    source_value = list(destination_value) + list(source_value)
                elif isinstance(destination_value, str) and isinstance(source_value, str):
                    source_value = destination_value + source_value
                else:
                    continue
            setattr(ds, destination, source_value) # merge or overwrite


    # these have more than one input tag that need to get combined or considered to get
    # busted down to classic
    # multi_in_remap_list = [
    #     ('MRAcquisitionFrequencyEncodingSteps', 'AcquisitionMatrix'),
    #     ('MRAcquisitionPhaseEncodingStepsInPlane', 'AcquisitionMatrix'),
    #     ('MRAcquisitionPhaseEncodingStepsOutOfPlane', 'AcquisitionMatrix'),
    #     ('RFEchoTrainLength', 'EchoTrainLength'),
    #     ('GradientEchoTrainLength', 'EchoTrainLength'),
    #     ('AcquisitionDateTime', 'AcquisitionDate + AcquisitionTime'),
    #     ('FrameAcquisitionDateTime', 'AcquisitionDate + AcquisitionTime'),
    # ]

    # Split AcquisitionDateTime into AcquisitionDate and AcquisitionTime
    if 'AcquisitionDateTime' in ds:
        acquisition_datetime = str(ds.AcquisitionDateTime or '')
        ds.AcquisitionDate = acquisition_datetime[:8]
        ds.AcquisitionTime = acquisition_datetime[8:].split('+', 1)[0].split('-', 1)[0]
    elif 'FrameAcquisitionDateTime' in ds:
        acquisition_datetime = str(ds.FrameAcquisitionDateTime or '')
        ds.AcquisitionDate = acquisition_datetime[:8]
        ds.AcquisitionTime = acquisition_datetime[8:].split('+', 1)[0].split('-', 1)[0]


    # Classic order: frequency rows, frequency columns, phase rows, phase columns.
    # Use the phase axis to place PE steps; FE occupies the other in-plane axis.
    if 'AcquisitionMatrix' not in ds and 'AcquisitionMatrix' not in opt_ds:
        frequency_steps = ds.get(
            'MRAcquisitionFrequencyEncodingSteps',
            opt_ds.get('MRAcquisitionFrequencyEncodingSteps',0),
        )
        phase_steps = ds.get(
            'MRAcquisitionPhaseEncodingStepsInPlane',
            opt_ds.get('MRAcquisitionPhaseEncodingStepsInPlane',0),
        )
        phase_direction = ds.get(
            'InPlanePhaseEncodingDirection',
            opt_ds.get('InPlanePhaseEncodingDirection',0),
        )
        # AcquisitionMatrix uses unsigned 16-bit integers. 
        valid_steps = all(
            isinstance(value, int) and 0 <= value <= 65535
            for value in (frequency_steps, phase_steps)
        )
        if valid_steps:
            if phase_direction == 'ROW':
                ds.AcquisitionMatrix = [0, frequency_steps, phase_steps, 0]
            elif phase_direction in ('COL', 'COLUMN'):
                ds.AcquisitionMatrix = [frequency_steps, 0, 0, phase_steps]

    if 'EchoTrainLength' not in ds and 'EchoTrainLength' not in opt_ds:
        rf_length = ds.get('RFEchoTrainLength', opt_ds.get('RFEchoTrainLength', 0))
        gradient_length = ds.get(
            'GradientEchoTrainLength', opt_ds.get('GradientEchoTrainLength', 0)
        )
        if rf_length or gradient_length:
            ds.EchoTrainLength = rf_length or gradient_length
            if rf_length and gradient_length:
                print(
                    'WARNING - Both RFEchoTrainLength and GradientEchoTrainLength '
                    'are non-zero; using RFEchoTrainLength for EchoTrainLength.'
                )

    # Print warning on 
    i_dont_know_what_to_do_with_these = [
        ('NominalCardiacTriggerDelayTime', 'TriggerTime'),
        ('ActualCardiacTriggerDelayTime', 'TriggerTime'),
        ('CardiacRRIntervalSpecified', 'NominalInterval'),
        ('RRIntervalTimeNominal', 'NominalInterval'),
        ('CardiacBeatRejectionTechnique', 'BeatRejectionFlag'),
        ('CardiacBeatRejectionTechnique', 'PVCRejection'),
        ('FrameLaterality', 'Laterality'),
        ('ContrastBolusAgentSequence', 'ContrastBolusAgent'),
        ('ContrastBolusAdministrationRouteSequence', 'ContrastBolusRoute'),
        ('ContrastBolusIngredientCodeSequence', 'ContrastBolusIngredient'),
    ]
    # disable any action on the things I don't know what to do with.
    # for source, destination in i_dont_know_what_to_do_with_these:
    #     if source in ds:
    #         print(f'WARNING: Enh to classic does not support remapping {source} to a classic location')
