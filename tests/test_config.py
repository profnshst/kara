"""Тесты core/config.py: apply_settings, load/save, атомарность."""

import json
import unittest

import _kara_testbase  # noqa: F401
from _kara_testbase import PROJECT_ROOT, KaraTestCase
from core import config


class ApplySettingsTests(KaraTestCase, unittest.TestCase):
    def test_valid_patch_applied(self):
        s, errors = config.apply_settings(
            {"ptt_key": "F10", "see_hotkey": "f11", "clip_hotkey": "f12",
             "chat_key": "Q", "tts_volume": "0.5"}
        )
        self.assertEqual(errors, {})
        self.assertEqual(s["ptt_key"], "f10")
        self.assertEqual(s["see_hotkey"], "f11")
        self.assertEqual(s["clip_hotkey"], "f12")
        self.assertEqual(s["chat_key"], "q")
        self.assertEqual(s["tts_volume"], 0.5)

    def test_non_dict_patch(self):
        s, errors = config.apply_settings(["f9"])
        self.assertEqual(s, config.DEFAULTS)
        self.assertIn("_", errors)

    def test_unknown_fields_ignored(self):
        s, errors = config.apply_settings({"hacker": "rm -rf", "tts_volume": 0.3})
        self.assertNotIn("hacker", s)
        self.assertEqual(errors, {})
        self.assertEqual(s["tts_volume"], 0.3)

    def test_hotkey_conflict_reports_both_and_reverts(self):
        s, errors = config.apply_settings({"ptt_key": "f10", "see_hotkey": "f10"})
        self.assertIn("ptt_key", errors)
        self.assertIn("see_hotkey", errors)
        self.assertEqual(s["ptt_key"], config.DEFAULTS["ptt_key"])
        self.assertEqual(s["see_hotkey"], config.DEFAULTS["see_hotkey"])

    def test_hotkey_conflict_with_base_keeps_base_value(self):
        base = dict(config.DEFAULTS)
        base["ptt_key"] = "f7"
        s, errors = config.apply_settings({"ptt_key": "f8", "clip_hotkey": "f8"}, base)
        self.assertIn("ptt_key", errors)
        self.assertIn("clip_hotkey", errors)
        self.assertEqual(s["ptt_key"], "f7")

    def test_three_way_hotkey_conflict(self):
        s, errors = config.apply_settings(
            {"ptt_key": "f3", "see_hotkey": "F3", "clip_hotkey": "f3"}
        )
        self.assertEqual(set(errors), {"ptt_key", "see_hotkey", "clip_hotkey"})
        self.assertEqual(s["ptt_key"], config.DEFAULTS["ptt_key"])
        self.assertEqual(s["see_hotkey"], config.DEFAULTS["see_hotkey"])
        self.assertEqual(s["clip_hotkey"], config.DEFAULTS["clip_hotkey"])

    def test_invalid_hotkeys(self):
        for bad in ("ctrl+a", "F13", "", "f0", "f", "F1; rm -rf /", None, 9):
            with self.subTest(bad=bad):
                s, errors = config.apply_settings({"ptt_key": bad})
                self.assertIn("ptt_key", errors)
                self.assertEqual(s["ptt_key"], config.DEFAULTS["ptt_key"])

    def test_chat_key_blocked_letters(self):
        for letter in "ghmb":
            with self.subTest(letter=letter):
                s, errors = config.apply_settings({"chat_key": letter.upper()})
                self.assertIn("chat_key", errors)
                self.assertEqual(s["chat_key"], config.DEFAULTS["chat_key"])

    def test_chat_key_must_be_single_latin_letter(self):
        for bad in ("ab", "", "1", "я", "!", " ", "a b", None):
            with self.subTest(bad=bad):
                s, errors = config.apply_settings({"chat_key": bad})
                self.assertIn("chat_key", errors)

    def test_chat_key_valid(self):
        s, errors = config.apply_settings({"chat_key": "k"})
        self.assertEqual(errors, {})
        self.assertEqual(s["chat_key"], "k")

    def test_volume_bounds(self):
        s, errors = config.apply_settings({"tts_volume": 0.0})
        self.assertEqual(s["tts_volume"], 0.0)
        self.assertEqual(errors, {})
        s, errors = config.apply_settings({"tts_volume": 1.0})
        self.assertEqual(s["tts_volume"], 1.0)
        self.assertEqual(errors, {})
        s, errors = config.apply_settings({"tts_volume": 0.876})
        self.assertEqual(s["tts_volume"], 0.88)

    def test_volume_out_of_range(self):
        for bad in (-0.01, 1.01, 5, -3, float("nan"), float("inf")):
            with self.subTest(bad=bad):
                s, errors = config.apply_settings({"tts_volume": bad})
                self.assertIn("tts_volume", errors)
                self.assertEqual(s["tts_volume"], config.DEFAULTS["tts_volume"])

    def test_volume_garbage(self):
        for bad in ("громко", "", None, [], {}):
            with self.subTest(bad=bad):
                s, errors = config.apply_settings({"tts_volume": bad})
                self.assertIn("tts_volume", errors)

    def test_errors_do_not_stop_other_fields(self):
        s, errors = config.apply_settings({"ptt_key": "junk", "tts_volume": 0.4})
        self.assertIn("ptt_key", errors)
        self.assertEqual(s["tts_volume"], 0.4)

    def test_partial_base_with_conflict_does_not_crash(self):
        """D2: откат конфликта не падает, если поля нет в base.

        Раньше откат делал base[field] и ронял KeyError. Теперь берётся
        base.get(field, DEFAULTS[field]), поэтому отсутствующее в base поле
        откатывается к дефолту, а не к исключению.
        """
        base = {"ptt_key": "f7"}
        patch = {"ptt_key": "f8", "see_hotkey": "f9", "clip_hotkey": "f8"}
        s, errors = config.apply_settings(patch, base)
        self.assertEqual(set(errors), {"ptt_key", "clip_hotkey"})
        self.assertEqual(s["ptt_key"], "f7", "значение из base потеряно")
        self.assertEqual(s["clip_hotkey"], config.DEFAULTS["clip_hotkey"])
        self.assertEqual(s["see_hotkey"], "f9")

    def test_empty_base_with_conflict_returns_settings_and_errors(self):
        """D2 полностью: даже base={} не роняет apply_settings.

        Раньше падало дважды: на config.py:93 (сборка seen) и на config.py:98
        (откат). Теперь отсутствующие в base поля берутся из DEFAULTS, поэтому
        функция возвращает (настройки, ошибки), как обещает контракт.
        """
        s, errors = config.apply_settings({"ptt_key": "f9", "see_hotkey": "f9"}, base={})
        self.assertEqual(set(errors), {"ptt_key", "see_hotkey"})
        self.assertEqual(s["ptt_key"], config.DEFAULTS["ptt_key"])
        self.assertEqual(s["see_hotkey"], config.DEFAULTS["see_hotkey"])

    def test_empty_base_without_conflict_does_not_crash(self):
        s, errors = config.apply_settings({"tts_volume": 0.5}, base={})
        self.assertNotIn("tts_volume", errors)
        self.assertEqual(s["tts_volume"], 0.5)

    def test_empty_base_with_all_three_hotkeys_same(self):
        s, errors = config.apply_settings(
            {"ptt_key": "f4", "see_hotkey": "f4", "clip_hotkey": "f4"}, base={}
        )
        self.assertEqual(set(errors), {"ptt_key", "see_hotkey", "clip_hotkey"})
        self.assertEqual(s["ptt_key"], config.DEFAULTS["ptt_key"])
        self.assertEqual(s["see_hotkey"], config.DEFAULTS["see_hotkey"])
        self.assertEqual(s["clip_hotkey"], config.DEFAULTS["clip_hotkey"])


class SettingsFileTests(KaraTestCase, unittest.TestCase):
    def test_settings_path_in_data_dir_at_import(self):
        # SETTINGS_PATH вычислен на импорте; каталог данных задан KARA_DATA_DIR.
        self.assertEqual(config.SETTINGS_PATH.name, "settings.json")
        self.assertNotEqual(config.SETTINGS_PATH.resolve(),
                            (_kara_testbase.PROJECT_ROOT / "settings.json").resolve())
        self.assertEqual(config.paths.DATA_DIR, self.data)

    def test_load_missing_returns_defaults(self):
        self.assertEqual(config.load_settings(), config.DEFAULTS)

    def test_save_then_load_roundtrip(self):
        settings = dict(config.DEFAULTS)
        settings["tts_volume"] = 0.35
        settings["chat_key"] = "k"
        config.save_settings(settings)
        self.assertEqual(config.load_settings(), settings)

    def test_save_writes_into_data_dir_not_project(self):
        config.save_settings(config.DEFAULTS)
        self.assertTrue((self.data / "settings.json").exists())
        self.assertFalse((self.project / "settings.json").exists())

    def test_save_leaves_no_tmp(self):
        config.save_settings(config.DEFAULTS)
        self.assertFalse((self.data / "settings.json.tmp").exists())

    def test_save_is_atomic_tmp_is_replaced(self):
        config.save_settings(dict(config.DEFAULTS, tts_volume=0.1))
        config.save_settings(dict(config.DEFAULTS, tts_volume=0.2))
        self.assertEqual(config.load_settings()["tts_volume"], 0.2)
        self.assertEqual(
            sorted(p.name for p in self.data.iterdir()), ["settings.json"]
        )

    def test_save_no_bom_and_utf8(self):
        config.save_settings(config.DEFAULTS)
        raw = (self.data / "settings.json").read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        json.loads(raw.decode("utf-8"))

    def test_load_corrupted_json_returns_defaults(self):
        (self.data / "settings.json").write_text("{не json", encoding="utf-8")
        self.assertEqual(config.load_settings(), config.DEFAULTS)

    def test_load_non_dict_json_returns_defaults(self):
        (self.data / "settings.json").write_text("[1,2,3]", encoding="utf-8")
        self.assertEqual(config.load_settings(), config.DEFAULTS)

    def test_load_garbage_values_keeps_defaults(self):
        (self.data / "settings.json").write_text(
            json.dumps({"ptt_key": "junk", "tts_volume": 99, "chat_key": "g"}),
            encoding="utf-8",
        )
        loaded = config.load_settings()
        self.assertEqual(loaded["ptt_key"], config.DEFAULTS["ptt_key"])
        self.assertEqual(loaded["tts_volume"], config.DEFAULTS["tts_volume"])
        self.assertEqual(loaded["chat_key"], config.DEFAULTS["chat_key"])

    def test_load_partial_settings_merges_defaults(self):
        (self.data / "settings.json").write_text(
            json.dumps({"chat_key": "k"}), encoding="utf-8"
        )
        loaded = config.load_settings()
        self.assertEqual(loaded["chat_key"], "k")
        self.assertEqual(loaded["ptt_key"], config.DEFAULTS["ptt_key"])

    def test_load_prefers_data_dir_over_legacy_project(self):
        (self.project / "settings.json").write_text(
            json.dumps({"chat_key": "z"}), encoding="utf-8"
        )
        (self.data / "settings.json").write_text(
            json.dumps({"chat_key": "k"}), encoding="utf-8"
        )
        self.assertEqual(config.load_settings()["chat_key"], "k")

    def test_load_legacy_project_file_when_data_dir_empty(self):
        (self.project / "settings.json").write_text(
            json.dumps({"chat_key": "k"}), encoding="utf-8"
        )
        self.assertEqual(config.load_settings()["chat_key"], "k")


class AccessPersistenceTests(KaraTestCase, unittest.TestCase):
    """Ступень доступа и «разрешить выход из папки» обязаны переживать перезапуск.

    Дефект (task-30): apply_settings не разбирал access_mode, workdir и
    allow_outside_paths — они писались в файл, но при чтении отбрасывались.
    Направление сброса небезопасное: выбранное человеком «только чтение» после
    перезапуска превращалось в песочницу, где запись РАЗРЕШЕНА.
    """

    def save_and_reload(self, patch):
        """Как настоящий перезапуск: записали на диск — прочитали заново."""
        merged, errors = config.apply_settings(patch, config.DEFAULTS)
        self.assertEqual(errors, {}, "настройки не приняты: %s" % errors)
        config.save_settings(merged)
        return config.load_settings()

    def test_read_only_survives_restart(self):
        """Самый неприятный случай: «только чтение» не должно стать песочницей."""
        loaded = self.save_and_reload({"access_mode": "read"})
        self.assertEqual(loaded["access_mode"], "read")
        self.assertNotEqual(
            loaded["access_mode"],
            config.DEFAULTS["access_mode"],
            "ограничение потерялось: режим сбросился в песочницу",
        )

    def test_all_three_steps_survive_restart(self):
        for mode in ("read", "sandbox", "workdir"):
            with self.subTest(mode=mode):
                self.assertEqual(self.save_and_reload({"access_mode": mode})["access_mode"], mode)

    def test_allow_outside_survives_restart(self):
        loaded = self.save_and_reload({"allow_outside_paths": True})
        self.assertIs(loaded["allow_outside_paths"], True)
        loaded = self.save_and_reload({"allow_outside_paths": False})
        self.assertIs(loaded["allow_outside_paths"], False)

    def test_workdir_survives_restart(self):
        loaded = self.save_and_reload({"workdir": "C:/work/Кара"})
        self.assertEqual(loaded["workdir"], "C:/work/Кара")

    def test_full_access_patch_survives_restart(self):
        loaded = self.save_and_reload(
            {"access_mode": "read", "allow_outside_paths": True, "workdir": "D:/проект"}
        )
        self.assertEqual(loaded["access_mode"], "read")
        self.assertIs(loaded["allow_outside_paths"], True)
        self.assertEqual(loaded["workdir"], "D:/проект")

    def test_garbage_access_mode_keeps_current_value(self):
        base = dict(config.DEFAULTS)
        base["access_mode"] = "read"
        merged, errors = config.apply_settings({"access_mode": "полный доступ"}, base)
        self.assertIn("access_mode", errors)
        self.assertEqual(merged["access_mode"], "read", "мусор не должен менять ступень")

    def test_garbage_access_mode_does_not_widen_access(self):
        """Мусор в файле не должен поднимать права до песочницы по умолчанию."""
        base = dict(config.DEFAULTS)
        base["access_mode"] = "read"
        merged, _ = config.apply_settings({"access_mode": 42}, base)
        self.assertEqual(merged["access_mode"], "read")

    def test_garbage_workdir_is_ignored(self):
        base = dict(config.DEFAULTS)
        base["workdir"] = "C:/work"
        merged, errors = config.apply_settings({"workdir": 123}, base)
        self.assertEqual(merged["workdir"], "C:/work")
        self.assertEqual(errors, {}, "мусор в пути — не повод ругаться на другие поля")

    def test_empty_workdir_means_default(self):
        base = dict(config.DEFAULTS)
        base["workdir"] = "C:/work"
        merged, errors = config.apply_settings({"workdir": "   "}, base)
        self.assertEqual(errors, {})
        self.assertEqual(merged["workdir"], "C:/work", "пустая строка — «по умолчанию»")

    def test_garbage_flag_reports_error_and_keeps_value(self):
        base = dict(config.DEFAULTS)
        base["allow_outside_paths"] = True
        merged, errors = config.apply_settings({"allow_outside_paths": "может быть"}, base)
        self.assertIn("allow_outside_paths", errors)
        self.assertIs(merged["allow_outside_paths"], True)

    def test_flag_accepts_strings(self):
        merged, errors = config.apply_settings({"allow_outside_paths": "да"})
        self.assertEqual(errors, {})
        self.assertIs(merged["allow_outside_paths"], True)

    def test_garbage_file_does_not_crash_load(self):
        (self.data / "settings.json").write_text(
            json.dumps(
                {
                    "access_mode": "полный доступ",
                    "workdir": [1, 2, 3],
                    "allow_outside_paths": "может быть",
                    "tts_volume": 0.5,
                }
            ),
            encoding="utf-8",
        )
        loaded = config.load_settings()  # не бросает
        self.assertEqual(loaded["access_mode"], config.DEFAULTS["access_mode"])
        self.assertEqual(loaded["workdir"], config.DEFAULTS["workdir"])
        self.assertIs(loaded["allow_outside_paths"], config.DEFAULTS["allow_outside_paths"])
        self.assertEqual(loaded["tts_volume"], 0.5, "соседние поля не пострадали")

    def test_known_modes_come_from_registry(self):
        from core.tools.registry import MODE_ORDER

        self.assertEqual(set(config._known_modes()), set(MODE_ORDER))
        self.assertIn("read", config._known_modes())


class ChatKeyListTests(KaraTestCase, unittest.TestCase):
    """Список букв в интерфейсе и проверка сохранения обязаны совпадать.

    Живая находка инспекции 09.11.2026: интерфейс предлагал «M» для клавиши
    диалога, а сохранение её отвергало («буква занята аватаром (G, H, M, B)»).
    Причина — список букв был скопирован в двух местах и разъехался. Теперь он
    один (`config.CHAT_KEY_LETTERS`), и это проверяется здесь: тест дешёвый, а
    ловит ошибку сразу, в отличие от прогона, который был полностью зелёным.
    """

    def test_letters_do_not_intersect_blocked(self):
        overlap = sorted(set(config.CHAT_KEY_LETTERS.lower()) & set(config.CHAT_KEY_BLOCKED))
        self.assertEqual(overlap, [], "интерфейс предложит занятую букву: %s" % overlap)

    def test_every_offered_letter_is_accepted(self):
        for letter in config.CHAT_KEY_LETTERS:
            with self.subTest(letter=letter):
                settings, errors = config.apply_settings({"chat_key": letter.upper()})
                self.assertEqual(errors, {}, "буква %s отклонена проверкой" % letter)
                self.assertEqual(settings["chat_key"], letter.lower())

    def test_blocked_letters_are_not_offered(self):
        offered = set(config.CHAT_KEY_LETTERS.lower())
        for letter in config.CHAT_KEY_BLOCKED:
            with self.subTest(letter=letter):
                self.assertNotIn(letter, offered)

    def test_letters_are_unique_latin(self):
        self.assertEqual(len(config.CHAT_KEY_LETTERS), len(set(config.CHAT_KEY_LETTERS)))
        self.assertTrue(config.CHAT_KEY_LETTERS.isascii())
        self.assertTrue(config.CHAT_KEY_LETTERS.isalpha())

    def test_ui_uses_the_shared_list(self):
        source = (PROJECT_ROOT / "core" / "settings_ui.py").read_text(encoding="utf-8")
        self.assertIn("CHAT_KEY_LETTERS", source, "интерфейс должен брать общий список")
        self.assertNotIn(
            '"acdefijklmnopqrstuvwxyz"', source,
            "в интерфейсе осталась своя копия списка букв",
        )


class AvatarModeTests(KaraTestCase, unittest.TestCase):
    """Режим окна аватара: dialog (Кара сама уходит) или manual (висит).

    Живая жалоба владельца 17.11.2026: «Кара не исчезает сама когда разговор
    закончен». Раньше режим жил ТОЛЬКО в настройках окна (клавиша M): случайное
    нажатие выключало автоскрытие, и починить это из «Настроек…» было нечем.
    """

    def test_default_is_dialog(self):
        self.assertEqual(config.DEFAULTS["avatar_mode"], "dialog")

    def test_field_has_a_human_name(self):
        self.assertIn("avatar_mode", config.FIELD_NAMES)

    def test_both_modes_accepted(self):
        for mode in ("dialog", "manual", "MANUAL"):
            with self.subTest(mode=mode):
                merged, errors = config.apply_settings({"avatar_mode": mode})
                self.assertEqual(errors, {})
                self.assertEqual(merged["avatar_mode"], mode.strip().lower())

    def test_garbage_keeps_previous_and_reports(self):
        base = dict(config.DEFAULTS)
        base["avatar_mode"] = "manual"
        for bad in ("", "висел", 42, None, ["dialog"]):
            with self.subTest(bad=bad):
                merged, errors = config.apply_settings({"avatar_mode": bad}, base)
                self.assertIn("avatar_mode", errors, "мусор должен попасть в ошибки")
                self.assertEqual(
                    merged["avatar_mode"], "manual", "мусор не должен менять режим"
                )


if __name__ == "__main__":
    unittest.main()
