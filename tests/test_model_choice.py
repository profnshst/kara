# -*- coding: utf-8 -*-
"""Выбор модели Кары: DeepSeek V4.1 Flash / GLM 5.3 Flash / Kimi K3.

Просьба владельца 01.12.2026: «сделать выбор модели через настройки Кары».
Проверяем: список из трёх моделей, проверку значения, «пусто = как в .env»,
и что выбранная модель реально уходит в запрос к шлюзу (без перезапуска).
"""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402
from _kara_testbase import KaraTestCase  # noqa: E402

from core import config  # noqa: E402
from core import llm as llm_mod  # noqa: E402


class ModelChoiceConfigTests(KaraTestCase, unittest.TestCase):
    def test_models_are_offered(self):
        #: 11.12.2026: владелец попросил добавить модель со зрением — Кара смотрит на
        #: экран, а зрительной в списке не было. Список стал из четырёх.
        values = [value for value, _label in config.MODEL_CHOICES]
        self.assertEqual(
            values,
            [
                "deepseek/deepseek-v4.1-flash-1214",
                "deepseek/deepseek-v4.1-flash",
                "deepseek/deepseek-v4-flash-vision-exp",
                "z-ai/glm-5.3-flash",
                "moonshotai/kimi-k3",
            ],
            "список моделей разошёлся с просьбой владельца",
        )
        for _value, label in config.MODEL_CHOICES:
            self.assertTrue(label.strip(), "у модели должна быть понятная подпись")

    def test_newest_snapshot_is_the_default(self):
        """15.12.2026: датированный снимок 1214 первый — значит он и по умолчанию.

        Замер: плавающая v4.1-flash на двух трудных задачах истратила бюджет
        размышлений и не ответила, а снимок ответил на все пять и дешевле вдвое.
        """
        from core import config

        self.assertEqual(config.MODEL_DEFAULT, "deepseek/deepseek-v4.1-flash-1214")

    def test_default_setting_means_env(self):
        self.assertEqual(config.DEFAULTS["model"], "", "пусто — «как в .env»")

    def test_resolve_model_prefers_setting(self):
        self.assertEqual(
            config.resolve_model({"model": "z-ai/glm-5.3-flash"}), "z-ai/glm-5.3-flash"
        )
        self.assertEqual(
            config.resolve_model({"model": "moonshotai/kimi-k3"}), "moonshotai/kimi-k3"
        )

    def test_resolve_model_falls_back_to_env(self):
        with mock.patch.object(config, "ZVENOAI_MODEL", "своя/модель-из-env"):
            self.assertEqual(config.resolve_model({}), "своя/модель-из-env")
            self.assertEqual(
                config.resolve_model({"model": "нет такой"}),
                "своя/модель-из-env",
                "мусор в настройке не должен ломать работу",
            )

    def test_apply_settings_accepts_each_model(self):
        for value in config.MODEL_VALUES:
            merged, errors = config.apply_settings({"model": value}, {})
            self.assertEqual(errors, {}, "модель %s не приняли" % value)
            self.assertEqual(merged["model"], value)

    def test_apply_settings_rejects_unknown_model(self):
        merged, errors = config.apply_settings({"model": "чужая/модель"}, {})
        self.assertTrue(errors.get("model"), "чужую модель обязаны отклонить")
        self.assertNotEqual(merged.get("model"), "чужая/модель")

    def test_empty_value_is_allowed(self):
        merged, errors = config.apply_settings({"model": ""}, {})
        self.assertEqual(errors, {})
        self.assertEqual(merged["model"], "")


class LlmModelTests(KaraTestCase, unittest.TestCase):
    """Модель берётся из настроек и меняется на ходу, без перезапуска."""

    def _llm(self, settings=None):
        with mock.patch.object(llm_mod, "ZVENOAI_API_KEY", "test-key"):
            return llm_mod.Llm(settings)

    def test_model_comes_from_settings(self):
        engine = self._llm({"model": "z-ai/glm-5.3-flash"})
        self.assertEqual(engine.model, "z-ai/glm-5.3-flash")

    def test_empty_setting_uses_env_model(self):
        engine = self._llm({"model": ""})
        self.assertEqual(engine.model, config.resolve_model({}))

    def test_use_settings_switches_model_on_the_fly(self):
        engine = self._llm({"model": "deepseek/deepseek-v4.1-flash"})
        self.assertEqual(engine.model, "deepseek/deepseek-v4.1-flash")
        engine.use_settings({"model": "moonshotai/kimi-k3"})
        self.assertEqual(engine.model, "moonshotai/kimi-k3", "модель не переключилась")

    def test_request_carries_the_chosen_model(self):
        """Имя модели уходит в запрос: проверяем на подменённом клиенте."""
        seen = []

        class FakeCompletions:
            def create(self, **kwargs):
                seen.append(kwargs)
                raise RuntimeError("дальше не нужно")

        class FakeClient:
            chat = type("Chat", (), {"completions": FakeCompletions()})()

        engine = self._llm({"model": "z-ai/glm-5.3-flash"})
        engine._client = FakeClient()
        engine._system_prompt = lambda *args, **kwargs: "система"
        with self.assertRaises(RuntimeError):
            asyncio.run(engine.ask("привет"))
        self.assertTrue(seen, "запрос не ушёл")
        self.assertEqual(
            seen[0].get("model"), "z-ai/glm-5.3-flash", "в запрос ушла не выбранная модель"
        )


if __name__ == "__main__":
    unittest.main()
