import unittest
from unittest.mock import Mock

from core import Config, Engine, parse_command, validate_source


class HerpstatTests(unittest.TestCase):
    def setUp(self):
        self.source = Mock()
        self.engine = Engine(Config(), self.source)
        self.data = self.source.get.return_value = {
            'system': dict(nickname='Herpstat', firmware=5.2, numberofoutputs=6,
                           safetyrelay='OFF (Normal Operation)', powerresets=2, ip='10.0.0.56'),
            'output1': dict(outputnickname='Fable heat', outputmode='Heat(Dimming)',
                            probereadingTEMP=86.7, currentsetting=89.0, poweroutput=100,
                            probereadingTEMPMIN=68.6, probereadingTEMPMAX=89.9,
                            enablehighlowalarm=1, lowalarm=65, highalarm=90, errorcode=0),
            'output2': dict(outputnickname='Fable uvb', outputmode='Lighting(OnOff)',
                            probereadingTEMP=0, poweroutput=100, errorcode=0),
            'output3': dict(outputnickname='Nickname3', outputmode='Cooling',
                            probereadingTEMP=83.9, currentsetting=70, poweroutput=100, errorcode=0),
            **{f'output{i}': dict(outputnickname=f'Nickname{i}', outputmode='Disabled',
                                 errorcode=0) for i in range(4, 7)}}

    def ask(self, text):
        return self.engine.execute(*parse_command(text))

    def test_summary(self):
        summary = self.ask('!herp')
        self.assertEqual(summary, 'Fable heat 86.7/89F (100%) | Fable uvb ON | Nickname3 83.9/70F (100%) | No errors')
        self.assertLessEqual(len(summary.encode()), 130)
        self.source.get.assert_called_once_with('Herpstat', self.engine.config.herpstat_url, ttl=0)

    def test_details(self):
        self.assertEqual(self.ask('fable 1'), 'Fable heat: Heat(Dimming) 86.7F Target 89F Power 100% Min 68.6 Max 89.9 Alarm 65-90F OK')
        self.data['output2']['poweroutput'] = 0
        self.assertEqual(self.ask('herpstat 2'), 'Fable uvb: Lighting(OnOff) OFF Power 0% OK')
        self.assertEqual(self.ask('herp 4'), 'Nickname4: Disabled')
        self.assertEqual(self.ask('fable STATUS'), 'Herpstat FW 5.2 | 3/6 enabled | Relay normal | 2 power resets | No errors')

    def test_faults(self):
        self.data['output3'].update(errorcode=2, errorcodedescription='Probe fault')
        for cmd in ('herp', 'herp 3', 'herp status'):
            self.assertIn('Probe fault', self.ask(cmd))
        del self.data['output1']
        with self.assertRaises(ValueError):
            validate_source('Herpstat', self.data, Config(), 0)
        self.assertIn('unavailable', self.ask('herp'))
        self.source.get.side_effect = TimeoutError()
        self.assertIn('timed out', self.ask('herp'))

    def test_usage(self):
        self.assertEqual(self.ask('herp 7'), self.ask('help fable'))
        self.source.get.assert_not_called()
