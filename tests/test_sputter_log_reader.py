import pandas as pd
import pytest

from nomad_dtu_nanolab_plugin.sputter_log_reader import (
    Deposition_Event,
    Lf_Event,
    Source_Ramp_Up_Event,
    Sub_Ramp_Down_Event,
    Sub_Ramp_Up_Event,
    filter_gas,
    map_heater_params_to_nomad,
    map_platen_bias_params_to_nomad,
    map_sputter_source_params_to_nomad,
)


@pytest.mark.parametrize(
    ('columns', 'expected'),
    [
        (
            {'Current': [1]},
            {'DC': True, 'RF': False, 'pulsed': False, 'plasma_type': 'DC'},
        ),
        (
            {
                'Current': [1],
                'Pulse Enable': [1],
                'Pulse Frequency': [50],
                'Reverse Time': [2],
            },
            {
                'DC': True,
                'RF': False,
                'pulsed': True,
                'plasma_type': 'pulsed_DC',
                'pulse_frequency': 50,
                'dead_time': 2,
            },
        ),
        (
            {'DC Bias': [1]},
            {'RF': True, 'plasma_type': 'RF', 'DC': False, 'pulsed': False},
        ),
    ],
)
def test_deposition_plasma_type(columns, expected):
    event = Deposition_Event('Deposition')
    event.data = pd.DataFrame(
        {f'Source 1 {name}': values for name, values in columns.items()}
    )
    params = {'deposition': {'taurus': {}}}

    event.get_plasma_type(params, 1)

    assert list(params['deposition']['taurus'].items()) == list(expected.items())


def test_disabled_cracker_does_not_require_other_zone_columns():
    event = Deposition_Event('Deposition')
    event.data = pd.DataFrame(
        {
            'Sulfur Cracker Control Enabled': [0],
            'Sulfur Cracker Zone 1 Current Temperature': [20],
        }
    )

    assert not event.is_cracker_enabled()
    assert event.get_cracker_params()['deposition']['s_cracker'] == {'enabled': False}


def test_ramp_up_uses_raw_data_to_detect_cracker_columns():
    event = Sub_Ramp_Up_Event('Substrate Ramp Up')
    event.data = pd.DataFrame(
        {
            'Time Stamp': pd.date_range('2025-01-01', periods=2, freq='min'),
            'Substrate Heater Temperature Setpoint': [20, 40],
            'PC Capman Pressure': [1, 1],
            **{f'PC MFC {number} Flow': [0, 0] for number in range(1, 7)},
            'Sulfur Cracker Zone 1 Current Temperature': [20, 20],
        }
    )

    result = event.get_params(
        raw_data=pd.DataFrame(), params={'deposition': {'rt': False}}
    )

    assert result['ramp_up_temp']['s_cracker'] == {'enabled': False}


def test_ramp_up_checks_zone_temperature_if_raw_data_has_cracker():
    event = Sub_Ramp_Up_Event('Substrate Ramp Up')
    event.data = pd.DataFrame(
        {
            'Time Stamp': pd.date_range('2025-01-01', periods=2, freq='min'),
            'Substrate Heater Temperature Setpoint': [20, 40],
            'PC Capman Pressure': [1, 1],
            **{f'PC MFC {number} Flow': [0, 0] for number in range(1, 7)},
            'Sulfur Cracker Control Enabled': [1, 1],
        }
    )
    raw_data = pd.DataFrame({'Sulfur Cracker Zone 1 Current Temperature': [20]})

    with pytest.raises(KeyError, match='Sulfur Cracker Zone 1 Current Temperature'):
        event.get_params(raw_data=raw_data, params={'deposition': {'rt': False}})


def test_source_ramp_up_uses_false_ignition_key_consistently():
    event = Source_Ramp_Up_Event('Source 1 Ramp Up', source=1)
    event.data = pd.DataFrame(
        {
            'Time Stamp': pd.to_datetime(['2025-01-01']),
            'Source 1 Output Setpoint': [10],
            'PC Capman Pressure': [1e-3],
        }
    )
    raw_data = pd.DataFrame(
        {
            'Source 1 Current': [0],
            'Source 1 DC Bias': [0],
            'Source 1 Fwd Power': [0],
            'Source 1 Rfl Power': [0],
        }
    )
    params = {'deposition': {'taurus': {'enabled': True}}}

    result = event.get_params(raw_data=raw_data, params=params)

    assert result['source_ramp_up']['taurus']['ignition'] is False
    assert 'source_ignition' not in result['source_ramp_up']['taurus']


def test_substrate_ramp_down_reads_deposition_rt_flag():
    event = Sub_Ramp_Down_Event('Substrate Ramp Down')
    event.data = pd.DataFrame(
        {
            'Time Stamp': pd.to_datetime(
                ['2025-01-01 00:00:00', '2025-01-01 00:01:00']
            ),
            'Substrate Heater Temperature Setpoint': [200, 100],
        }
    )

    result = event.get_params(params={'deposition': {'rt': False}})

    expected_slope = 100
    assert result['sub_ramp_down']['temp_slope'] == expected_slope
    assert result['sub_ramp_down']['duration'] == pd.Timedelta(minutes=1)


@pytest.mark.parametrize(
    ('power_type', 'columns', 'expected'),
    [
        (
            'RF',
            {'DC Bias': [1, 3], 'Fwd Power': [10, 14], 'Rfl Power': [2, 4]},
            {'dc_bias': [1, 3], 'fwd_power': [10, 14], 'rfl_power': [2, 4]},
        ),
        (
            'DC',
            {'Voltage': [100, 200], 'Current': [1, 3]},
            {'voltage': [100, 200], 'current': [1, 3]},
        ),
        (
            'pulsed_DC',
            {
                'Voltage': [100, 200],
                'Current': [1, 3],
                'Pulse Frequency': [50, 60],
                'Reverse Time': [2, 4],
            },
            {
                'voltage': [100, 200],
                'current': [1, 3],
                'pulse_frequency': [50, 60],
                'dead_time': [2, 4],
            },
        ),
    ],
)
def test_source_power_series(power_type, columns, expected):
    event = Lf_Event('step')
    event.data = pd.DataFrame(
        {f'Source 2 {key}': value for key, value in columns.items()}
    )
    params = {'step': {'sources': {'source': {'power_supply': {'existing': True}}}}}
    time = [0.0, 2.0]
    if power_type == 'RF':
        event.get_rf_power_supply_params('source', 2, time, params)
    else:
        event.get_dc_power_supply_params('source', 2, power_type, time, params)

    supply = params['step']['sources']['source']['power_supply']
    assert supply['existing'] is True
    for name, values in expected.items():
        assert supply[f'avg_{name}'] == sum(values) / len(values)
        assert supply[name] == {'value': values, 'time': time}
    assert len(supply) == 1 + 2 * len(expected)


def test_platen_and_heater_series():
    event = Lf_Event('step')
    event.data = pd.DataFrame(
        {
            'Time Stamp': pd.to_datetime(
                ['2025-01-01 00:00:00', '2025-01-01 00:00:02']
            ),
            'PC Substrate Shutter Open': [0, 1],
            'Power Supply 7 Output Setpoint': [10, 20],
            'Power Supply 7 DC Bias': [1, 3],
            'Power Supply 7 Fwd Power': [12, 14],
            'Power Supply 7 Rfl Power': [2, 4],
            'Substrate Heater Temperature': [20, 30],
            'Substrate Heater Temperature 2': [40, 50],
            'Substrate Heater Temperature Setpoint': [60, 70],
        }
    )
    params = {'step': {'environment': {}}}
    event.get_platen_bias_params(params)
    event.get_substrate_heater_params(params)
    environment = params['step']['environment']
    assert environment['platen_bias']['shutter_open'] == {
        'value': [False, True],
        'time': [0.0, 2.0],
        'mode_value': False,
    }
    for target, expected in [
        (
            environment['platen_bias']['power_supply'],
            {
                'power_sp': [10, 20],
                'dc_bias': [1, 3],
                'fwd_power': [12, 14],
                'rfl_power': [2, 4],
            },
        ),
        (
            environment['heater'],
            {'temp_1': [20, 30], 'temp_2': [40, 50], 'temp_sp': [60, 70]},
        ),
    ]:
        for name, values in expected.items():
            assert target[f'avg_{name}'] == sum(values) / 2
            assert target[name] == {'value': values, 'time': [0.0, 2.0]}
    assert environment['platen_bias']['power_supply']['power_type'] == 'RF'


def test_missing_power_column_still_raises():
    event = Lf_Event('step')
    event.data = pd.DataFrame({'Source 1 Voltage': [1]})
    params = {'step': {'sources': {'source': {'power_supply': {}}}}}
    with pytest.raises(KeyError, match='Source 1 Current'):
        event.get_dc_power_supply_params('source', 1, 'DC', [0], params)
    assert params['step']['sources']['source']['power_supply']['voltage'] == {
        'value': [1],
        'time': [0],
    }


def test_gas_events_use_the_correct_mfc_and_threshold():
    data = pd.DataFrame(
        {'Time Stamp': pd.date_range('2025-01-01', periods=20, freq='s')}
    )
    for number in range(1, 7):
        data[f'PC MFC {number} Setpoint'] = [0] * number + [2] * (20 - number)
        data[f'PC MFC {number} Flow'] = [2] * 19 + [1]

    events = filter_gas(data)
    assert [event.name for event in events] == [
        'PH3 On',
        'NH3 On',
        'H2S On',
        'Ar On',
        'N2 On',
        'O2 On',
    ]
    for event, number in zip(events, [4, 5, 6, 1, 2, 3]):
        assert event.cond.tolist() == [False] * number + [True] * (19 - number) + [
            False
        ]


@pytest.mark.parametrize('feedback_count', [0, 1, 2])
def test_cracker_feedback_requires_both_columns(feedback_count):
    event = Lf_Event('step')
    columns = {
        'Time Stamp': pd.to_datetime(['2025-01-01 00:00:00', '2025-01-01 00:00:02']),
        'Sulfur Cracker Control Enabled': [0, 1],
        **{
            f'Sulfur Cracker Zone {number} Current Temperature': [number, number + 2]
            for number in range(1, 4)
        },
    }
    feedback = [
        'Sulfur Cracker Control Valve PulseWidth Setpoint Feedback',
        'Sulfur Cracker Control Setpoint Feedback',
    ]
    for column in feedback[:feedback_count]:
        columns[column] = [2, 4]
    event.data = pd.DataFrame(columns)
    params = {'step': {'sources': {}}}
    event.get_s_cracker_step_params(params)
    cracker = params['step']['sources']['s_cracker']
    for number in range(1, 4):
        assert cracker[f'avg_zone{number}_temp'] == number + 1
        assert cracker[f'zone{number}_temp'] == {
            'value': [number, number + 2],
            'time': [0.0, 2.0],
        }
    for name in ['valve_on_time', 'valve_frequency']:
        if feedback_count == len(feedback):
            assert cracker[f'avg_{name}'] == sum([2, 4]) / len(feedback)
            assert cracker[name] == {'value': [2, 4], 'time': [0.0, 2.0]}
        else:
            assert f'avg_{name}' not in cracker
            assert cracker[name] == {}


def test_mapping_order_and_units():
    step = {'step': {'environment': {'platen_bias': {}}}}
    platen = map_platen_bias_params_to_nomad('step', step)
    assert platen[0] == [
        ['step', 'environment', 'platen_bias', 'shutter_open', 'value'],
        ['source_shutter_open', 'value'],
        'V',
    ]
    assert [row[1] for row in platen[4:10]] == [
        ['vapor_source', 'avg_power_sp'],
        ['vapor_source', 'power_sp', 'value'],
        ['vapor_source', 'power_sp', 'time'],
        ['vapor_source', 'avg_dc_bias'],
        ['vapor_source', 'dc_bias', 'value'],
        ['vapor_source', 'dc_bias', 'time'],
    ]
    assert map_platen_bias_params_to_nomad('step', {'step': {'environment': {}}}) == []
    heater = map_heater_params_to_nomad('step')
    assert [row[1] for row in heater[:3]] == [
        ['avg_temperature_1'],
        ['avg_temperature_2'],
        ['avg_temperature_setpoint'],
    ]
    pulsed = map_sputter_source_params_to_nomad('step', 'source', 'pulsed_DC')
    assert [row[2] for row in pulsed[-6:]] == [
        'kHz',
        'kHz',
        'second',
        'microsecond',
        'microsecond',
        'second',
    ]
