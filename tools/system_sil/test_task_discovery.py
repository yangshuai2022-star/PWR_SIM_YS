"""Task discovery must expose source observations without scheduling guesses."""
from pathlib import Path
import tempfile
import unittest

from project_analysis import analyze, tasks_for


SOURCE = r'''
typedef void (*TaskFn)(void);
static unsigned divider;
static int task_1ms_flag;
void FastIsr(void) {
    if (++divider >= 10u) {
        divider = 0;
        task_1ms_flag = 1;
    }
}
void ProtectionTask(void) { }
void BackgroundTask(void) {
    if (task_1ms_flag) {
        task_1ms_flag = 0;
        ProtectionTask();
    }
}
static TaskFn task_table[] = { FastIsr, ProtectionTask };
void Init(void) {
    Interrupt_register(3, FastIsr);
    xTaskCreate(BackgroundTask, "bg", 128, 0, 3, 0);
}
'''


class TaskDiscoveryTests(unittest.TestCase):
    def analyze_source(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            unit = root / "firmware.i"
            unit.write_text('# 1 "firmware.c"\n' + SOURCE)
            return analyze([unit], root, root, {}, ['firmware.c'], 'database')

    def test_candidates_keep_unknown_timing_unknown(self):
        result = self.analyze_source()
        candidates = result['task_candidates']
        interrupt = next(item for item in candidates if item['kind'] == 'interrupt_registration')
        rtos = next(item for item in candidates if item['kind'] == 'rtos_task_registration')
        divider = next(item for item in candidates if item['kind'] == 'software_divider')
        handoff = next(item for item in candidates if item['kind'] == 'flag_handoff')
        table = next(item for item in candidates if item['kind'] == 'function_table')
        self.assertEqual((interrupt['entry'], interrupt['period_status']), ('FastIsr', 'UNKNOWN_TRIGGER'))
        self.assertEqual((rtos['entry'], rtos['period_ns']), ('BackgroundTask', None))
        self.assertEqual((divider['counter'], divider['divisor'], divider['period_ns']), ('divider', 10, None))
        self.assertEqual(divider['released_flags'], ['task_1ms_flag'])
        self.assertEqual(handoff['flag'], 'task_1ms_flag')
        self.assertEqual(handoff['consumers'][0]['calls'], ['ProtectionTask'])
        self.assertEqual((table['table'], table['entries']), ('task_table', ['FastIsr', 'ProtectionTask']))

    def test_configured_task_roots_at_selected_handler(self):
        result = self.analyze_source()
        cfg = {
            'model': 'pfc_dab',
            'schedule_mode': 'native',
            'bindings': {'unused': ['Init', []]},
            'tasks': {'background': ['BackgroundTask', []]},
            'periods_ns': {'background': 1_000_000},
            'phase_ns': {'background': 200_000},
            'priority': {'background': 4},
        }
        tasks = tasks_for(cfg, result['functions'])
        task = next(item for item in tasks if item.get('role') == 'background')
        self.assertEqual(task['entry'], 'sil_job_background')
        self.assertEqual((task['callback'], task['route']), ('BackgroundTask', 'configured_task'))
        self.assertIn('firmware.c::BackgroundTask', task['reachable'])
        self.assertIn('firmware.c::ProtectionTask', task['reachable'])
        self.assertEqual(task['period_ns'], 1_000_000)
        self.assertEqual(task['phase_ns'], 200_000)

    def test_mcu_task_marks_the_configured_irq_route(self):
        result = self.analyze_source()
        cfg = {
            'model': 'pfc_dab',
            'schedule_mode': 'mcu',
            'bindings': {'unused': ['Init', []]},
            'tasks': {'fast': ['FastIsr', []]},
            'periods_ns': {'fast': 20_000},
            'irq': {
                'register': 'IrqRegister', 'enable': 'IrqEnable', 'disable': 'IrqDisable',
                'global_enable': 'IrqGlobalEnable', 'global_disable': 'IrqGlobalDisable',
                'channels': {'fast': 7},
            },
        }
        task = next(item for item in tasks_for(cfg, result['functions']) if item.get('role') == 'fast')
        self.assertEqual((task['entry'], task['callback'], task['irq_channel'], task['route']),
                         ('sil_job_fast', 'FastIsr', 7, 'configured_irq'))


if __name__ == '__main__':
    unittest.main()
