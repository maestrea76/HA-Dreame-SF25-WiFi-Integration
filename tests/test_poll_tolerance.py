"""A transient cloud failure must not flip every entity; no HA installation needed."""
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


class DreameApiError(Exception):
    pass


class DreameAuthError(Exception):
    pass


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


def _load_coordinator():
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
        f'{PACKAGE}.api': _module(
            f'{PACKAGE}.api', DreameApiError=DreameApiError,
            DreameAuthError=DreameAuthError, DreameSF25Client=object),
        f'{PACKAGE}.modes': _module(f'{PACKAGE}.modes', DreameSF25Modes=lambda *args: Mock()),
        f'{PACKAGE}.mqtt': _module(f'{PACKAGE}.mqtt', DreameSF25Mqtt=lambda *args: Mock()),
    }
    # patch.dict keeps these stubs away from the other test modules
    with patch.dict(sys.modules, stubs):
        for name in ('const', 'coordinator'):
            spec = importlib.util.spec_from_file_location(f'{PACKAGE}.{name}', ROOT / f'{name}.py')
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
    return module


coordinator_module = _load_coordinator()
STATUS = (2, 1)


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

    async def test_first_refresh_failure_is_reported_at_once(self):
        self.answer = DreameApiError('80001')
        with self.assertRaises(UpdateFailed):
            await self.poll()

    async def test_two_failures_keep_the_last_values_and_the_third_raises(self):
        await self.poll()
        self.answer = DreameApiError('80001')
        self.assertEqual(await self.poll(), {STATUS: 1})
        self.assertEqual(await self.poll(), {STATUS: 1})
        with self.assertRaises(UpdateFailed):
            await self.poll()

    async def test_successful_poll_resets_the_count(self):
        await self.poll()
        for _ in range(3):
            self.answer = DreameApiError('80001')
            await self.poll()
            await self.poll()
            self.answer = {STATUS: 1}
            await self.poll()
            self.assertEqual(self.coordinator._poll_failures, 0)

    async def test_tolerated_failure_without_push_retries_fast(self):
        await self.poll()
        self.coordinator.mqtt.connected = False
        self.answer = DreameApiError('80001')
        await self.poll()
        self.assertEqual(
            self.coordinator.update_interval.total_seconds(),
            coordinator_module.SCAN_INTERVAL_POLL)

    async def test_push_resets_the_count(self):
        await self.poll()
        self.answer = DreameApiError('80001')
        await self.poll()
        await self.poll()
        self.coordinator._apply_push({STATUS: 2})
        self.assertEqual(await self.poll(), {STATUS: 2})

    async def test_authentication_failure_is_never_tolerated(self):
        await self.poll()
        self.answer = DreameAuthError('rejected')
        with self.assertRaises(ConfigEntryAuthFailed):
            await self.poll()


if __name__ == '__main__':
    unittest.main()
