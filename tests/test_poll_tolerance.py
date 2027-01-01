"""Periodic poll keeps last values only for cloud command timeout 80001."""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1] / 'custom_components' / 'dreame_sf25'
PACKAGE = 'sf25_poll'


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__path__ = []
    module.__dict__.update(attrs)
    return module


class UpdateFailed(Exception):
    pass


class ConfigEntryAuthFailed(Exception):
    pass


class DataUpdateCoordinator:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass, logger, **kwargs):
        self.hass = hass
        self.data = None
        self.update_interval = kwargs['update_interval']

    def async_set_updated_data(self, data):
        self.data = data


def _load_api():
    package = types.ModuleType('dreame_sf25')
    package.__path__ = [str(ROOT)]
    sys.modules.setdefault('dreame_sf25', package)
    for name in ('const', 'api'):
        if f'dreame_sf25.{name}' not in sys.modules:
            spec = importlib.util.spec_from_file_location(
                f'dreame_sf25.{name}', ROOT / f'{name}.py')
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
    return sys.modules['dreame_sf25.api']


def _load_coordinator(api):
    stubs = {
        'homeassistant': _module('homeassistant'),
        'homeassistant.config_entries': _module('homeassistant.config_entries', ConfigEntry=object),
        'homeassistant.core': _module('homeassistant.core', HomeAssistant=object, callback=lambda fn: fn),
        'homeassistant.exceptions': _module(
            'homeassistant.exceptions', ConfigEntryAuthFailed=ConfigEntryAuthFailed),
        'homeassistant.helpers': _module('homeassistant.helpers'),
        'homeassistant.helpers.update_coordinator': _module(
            'homeassistant.helpers.update_coordinator',
            DataUpdateCoordinator=DataUpdateCoordinator, UpdateFailed=UpdateFailed),
        PACKAGE: _module(PACKAGE),
        f'{PACKAGE}.api': api,
        f'{PACKAGE}.modes': _module(f'{PACKAGE}.modes', DreameSF25Modes=lambda *args: Mock()),
        f'{PACKAGE}.mqtt': _module(f'{PACKAGE}.mqtt', DreameSF25Mqtt=lambda *args: Mock()),
    }
    with patch.dict(sys.modules, stubs):
        for name in ('const', 'coordinator'):
            spec = importlib.util.spec_from_file_location(f'{PACKAGE}.{name}', ROOT / f'{name}.py')
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
    return module


api = _load_api()
coordinator_module = _load_coordinator(api)
STATUS = (2, 1)
TIMEOUT_PAYLOAD = {
    'code': 80001,
    'success': False,
    'data': None,
    'msg': 'command timeout',
}


class CommandTimeoutApiTests(unittest.TestCase):
    def setUp(self):
        self.client = api.DreameSF25Client('test@example.invalid', 'unused', 'eu')
        self.client.did = '12345'
        self.client._ensure_token = Mock()

    def test_rpc_80001_is_a_command_timeout(self):
        self.client._api = Mock(return_value=TIMEOUT_PAYLOAD)
        with self.assertRaises(api.DreameCommandTimeout):
            self.client.get_properties([STATUS])

    def test_rpc_other_code_stays_a_generic_api_error(self):
        self.client._api = Mock(return_value={'success': False, 'code': 500})
        with self.assertRaises(api.DreameApiError) as raised:
            self.client.get_properties([STATUS])
        self.assertNotIsInstance(raised.exception, api.DreameCommandTimeout)


class PollToleranceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.answer = {STATUS: 1}
        hass = types.SimpleNamespace(async_add_executor_job=self.executor)
        entry = types.SimpleNamespace(options={}, entry_id='test-entry')
        client = types.SimpleNamespace(get_properties=self.get_properties)
        self.coordinator = coordinator_module.DreameSF25Coordinator(hass, entry, client)
        self.coordinator.mqtt.connected = True

    async def executor(self, fn, *args):
        return fn(*args)

    def get_properties(self, props):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def poll(self):
        data = await self.coordinator._async_update_data()
        self.coordinator.data = data
        return data

    async def test_poll_keeps_values_right_after_boot(self):
        # time.monotonic() empieza cerca de 0 en un equipo recien arrancado
        with patch.object(coordinator_module.time, 'monotonic', return_value=5.0):
            self.assertEqual(await self.poll(), {STATUS: 1})

    async def test_first_refresh_timeout_is_reported_at_once(self):
        self.answer = api.DreameCommandTimeout('80001')
        with self.assertRaises(UpdateFailed):
            await self.poll()

    async def test_two_timeouts_keep_the_last_values_and_the_third_raises(self):
        await self.poll()
        self.answer = api.DreameCommandTimeout('80001')
        self.assertEqual(await self.poll(), {STATUS: 1})
        self.assertEqual(await self.poll(), {STATUS: 1})
        with self.assertRaises(UpdateFailed):
            await self.poll()

    async def test_generic_api_error_fails_on_the_first_poll(self):
        await self.poll()
        self.answer = api.DreameApiError('HTTP 500')
        with self.assertRaises(UpdateFailed):
            await self.poll()

    async def test_successful_poll_resets_the_timeout_count(self):
        await self.poll()
        self.answer = api.DreameCommandTimeout('80001')
        await self.poll()
        await self.poll()
        self.answer = {STATUS: 1}
        await self.poll()
        self.answer = api.DreameCommandTimeout('80001')
        self.assertEqual(await self.poll(), {STATUS: 1})
        self.assertEqual(await self.poll(), {STATUS: 1})
        with self.assertRaises(UpdateFailed):
            await self.poll()

    async def test_push_does_not_reset_the_timeout_count(self):
        await self.poll()
        self.answer = api.DreameCommandTimeout('80001')
        await self.poll()
        await self.poll()
        self.coordinator._apply_push({STATUS: 2})
        with self.assertRaises(UpdateFailed):
            await self.poll()

    async def test_authentication_failure_is_never_tolerated(self):
        await self.poll()
        self.answer = api.DreameAuthError('rejected')
        with self.assertRaises(ConfigEntryAuthFailed):
            await self.poll()


if __name__ == '__main__':
    unittest.main()
