"""Global hotkeys for Auren: valid Win32 combinations, no clash with the emergency stop."""
from __future__ import annotations


def test_app_hotkeys_are_valid_and_do_not_clash_with_emergency_stop():
    from app import hotkeys
    from safety import emergency_stop as es

    open_mods, open_vk = es._parse_hotkey(hotkeys.OPEN_HOTKEY)
    talk_mods, talk_vk = es._parse_hotkey(hotkeys.TALK_HOTKEY)
    assert (open_mods, open_vk) == (es.MOD_CONTROL | es.MOD_ALT, 0x20)
    assert (talk_mods, talk_vk) == (es.MOD_CONTROL | es.MOD_ALT, 0x56)
    assert (open_mods | es.MOD_SHIFT, open_vk) != es._parse_hotkey(es.HOTKEY_NAME)
    assert (talk_mods, talk_vk) != (open_mods, open_vk)
    assert es.MOD_NOREPEAT == 0x4000


def test_global_hotkeys_stop_without_start_is_safe():
    from app.hotkeys import GlobalHotkeys

    keys = GlobalHotkeys(lambda: None, lambda: None)
    keys.stop()
    assert keys.registered == []
