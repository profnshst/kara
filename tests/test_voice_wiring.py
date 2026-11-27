"""Тесты встраивания распознавания голоса: диалог, инструмент, настройки, трей.

Герметично: настоящий движок не поднимается (voice_id подменяется заглушкой с тем
же интерфейсом), микрофона и сети нет, каталог данных — временный
(tests/_kara_testbase.py). Живой микрофон проверяется отдельным сценарием.
"""

import asyncio
import math
import sys
import types
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402  (ставит KARA_DATA_DIR до core.*)

from core import config  # noqa: E402
from core import llm as llm_mod  # noqa: E402
from core import main as main_mod  # noqa: E402
from core.tools import voice as voice_tools  # noqa: E402

OWNER = "owner"
OTHER = "other"
UNSURE = "unsure"
NONE = "none"


# --- заглушка core/voice_id ----------------------------------------------


class FakeVoiceError(RuntimeError):
    """Аналог VoiceIdError: человеческий текст отказа."""


class FakeVoiceId:
    """Тот же публичный интерфейс, что у VoiceId, но без модели и файлов."""

    def __init__(
        self,
        *,
        engine="auto",
        data_dir=None,
        enabled=True,
        verdict=NONE,
        name="Хозяин",
        score=0.92,
        delay=0.0,
    ):
        self.enabled = bool(enabled)
        self._low, self._high = 0.45, 0.60
        self._profiles = []
        self.enrolled = []
        self.forgotten = []
        self.fail_enroll = ""
        self.fail_ready = ""
        self.identify_error = None
        self.verdict = verdict
        self.name = name
        self.score = score
        self.delay = delay
        self.identified = []

    # состояние
    def set_enabled(self, value):
        self.enabled = bool(value)

    @property
    def ready(self):
        return not self.fail_ready

    @property
    def reason(self):
        return self.fail_ready

    def thresholds(self):
        return (self._low, self._high)

    def set_thresholds(self, low, high):
        bottom, top = float(low), float(high)
        if not bottom < top:
            raise FakeVoiceError("Пороги должны идти по возрастанию.")
        self._low, self._high = bottom, top

    # проверка говорящего (ядро зовёт именно identify: пороги настроек — здесь)
    def identify(self, samples, rate):
        import time as _time

        self.identified.append((len(samples), int(rate)))
        if self.delay:
            _time.sleep(self.delay)
        if self.identify_error:
            raise self.identify_error
        return SimpleNamespace(
            verdict=self.verdict, name=self.name, score=self.score, reason=""
        )

    # профили
    def profiles(self):
        return [dict(item) for item in self._profiles]

    def enroll(self, name, samples):
        if self.fail_enroll:
            raise FakeVoiceError(self.fail_enroll)
        self.enrolled.append((name, len(list(samples))))
        record = {
            "name": name,
            "samples": len(list(samples)),
            "created": "2026-11-06T08:00:00+03:00",
        }
        self._profiles = [item for item in self._profiles if item["name"] != name]
        self._profiles.append(record)
        return "Запомнила голос: %s (%d записей)" % (name, record["samples"])

    def forget(self, name):
        self.forgotten.append(name)
        before = len(self._profiles)
        self._profiles = [item for item in self._profiles if item["name"] != name]
        if len(self._profiles) == before:
            return "Такого голоса нет: %s" % name
        return "Забыла голос: %s" % name


def fake_module(verdict=NONE, name="Хозяин", score=0.92, delay=0.0):
    """Модуль-заглушка core.voice_id с тем же публичным интерфейсом."""

    def make_id(**kwargs):
        kwargs.setdefault("verdict", verdict)
        kwargs.setdefault("name", name)
        kwargs.setdefault("score", score)
        kwargs.setdefault("delay", delay)
        return FakeVoiceId(**kwargs)

    return SimpleNamespace(
        ENGINE_AUTO="auto",
        VERDICT_OWNER=OWNER,
        VERDICT_OTHER=OTHER,
        VERDICT_UNSURE=UNSURE,
        VERDICT_NONE=NONE,
        DEFAULT_LOW=0.45,
        DEFAULT_HIGH=0.60,
        MAX_SAMPLES=5,
        VoiceIdError=FakeVoiceError,
        VoiceId=make_id,
    )


class FakeBridge:
    def __init__(self):
        self.sent = []
        self.on_message = None

    async def send(self, payload):
        self.sent.append(payload)

    def notes(self):
        return [item.get("text", "") for item in self.sent if item.get("type") == "chat_note"]


class ImmediateThread:
    """Поток, который выполняется сразу: тесты не должны ждать планировщик."""

    def __init__(self, target=None, daemon=None, **kwargs):
        self._target = target

    def start(self):
        if self._target is not None:
            self._target()


def write_wav(path: Path, seconds=3.0, rate=16000, freq=440.0) -> Path:
    """Настоящий wav на диске: инструмент должен читать файлы, а не заглушки.

    Длина по умолчанию — 3 секунды: ядро принимает в профиль только записи от
    VOICE_ENROLL_MIN_SECONDS (2 с), потому что из короткой фразы отпечаток голоса
    выходит шумным. Это требование владельца — фразы по 3–5 секунд.
    """
    import numpy

    frames = int(seconds * rate)
    wave_data = numpy.sin(2 * math.pi * freq * numpy.arange(frames) / rate) * 0.3
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes((wave_data * 32767).astype("<i2").tobytes())
    return path


# --- общий каркас тестов --------------------------------------------------


class VoiceTestCase(_kara_testbase.KaraTestCase):
    def setUp(self):
        super().setUp()
        voice_tools.set_core(None)
        self._voice_patcher = mock.patch.object(voice_tools, "_OWN_INSTANCE", None)
        self._voice_patcher.start()
        self.addCleanup(self._voice_patcher.stop)

    def make_kara(self, module, settings=None):
        """Kara без звука, моста и модели: только те поля, что нужны голосу."""
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = dict(config.DEFAULTS)
        kara.settings.update(settings or {})
        kara.bridge = FakeBridge()
        kara.llm = SimpleNamespace(memory_provider=None, speaker_provider=None)
        kara._speaker = None
        kara._voice_instance = None
        kara._enroll = None
        kara._enroll_task = None
        kara._loop = None
        kara._closed = False
        kara._closing = False
        kara.transcribed = []

        async def fake_transcribe(path):
            kara.transcribed.append(str(path))
            return "привет"

        kara.transcribe = fake_transcribe
        kara.said = []
        kara.answered = []

        async def fake_converse(text, ts=None):
            # ts — метка момента приёма реплики (task-47), для проверок не нужна.
            kara.answered.append(text)

        kara.converse = fake_converse
        kara.notices = []

        async def fake_notify(text, voice=True):
            kara.notices.append(text)

        kara.notify_user = fake_notify

        async def fake_speak(text):
            kara.said.append(text)

        kara.speak = fake_speak

        async def fake_idle(*args, **kwargs):
            return None

        kara._idle = fake_idle
        kara._voice_module = (lambda: module) if module is not None else _no_module
        return kara

    def wav_path(self, name="фраза.wav") -> str:
        return str(write_wav(self.tempdir / name))

    def read_journal(self) -> str:
        from core.tools import journal

        path = journal.journal_path()
        return path.read_text(encoding="utf-8") if path.exists() else ""


def _no_module():
    raise ImportError("модуля голоса нет")


# --- поведение диалога ----------------------------------------------------


class VoiceFlowTests(VoiceTestCase, unittest.IsolatedAsyncioTestCase):
    async def run_turn(self, verdict, settings=None, module=None, score=0.92):
        module = module if module is not None else fake_module(verdict, score=score)
        kara = self.make_kara(module, settings)
        with mock.patch.object(main_mod, "remove_wav", lambda path: None):
            await kara.voice_turn(self.wav_path())
        return kara

    async def test_owner_reaches_model(self):
        kara = await self.run_turn(OWNER)
        self.assertEqual(kara.transcribed, [str(self.tempdir / "фраза.wav")])
        self.assertEqual(kara.answered, ["привет"])
        self.assertEqual(kara._speaker.verdict, OWNER)

    async def test_owner_context_names_the_person(self):
        """Строка называет ЧЕЛОВЕКА, а не «хозяина»: профилей может быть два.

        Живая жалоба владельца 18.11.2026 («Путает»): при совпадении с профилем
        жены промпт получал «Обращается хозяин (уверенно), профиль: Анна» —
        противоречие, из-за которого Кара и путала людей.
        """
        kara = await self.run_turn(OWNER)
        text = kara._speaker_text()
        self.assertIn("Хозяин", text)
        self.assertNotIn("хозяин", text.lower())

    async def test_other_with_ignore_voice_blocked(self):
        path = self.wav_path()
        module = fake_module(OTHER, name="", score=0.2)
        kara = self.make_kara(module, {"ignore_other_voices": True})
        with mock.patch.object(main_mod, "remove_wav", lambda path: None):
            await kara.voice_turn(path)
        self.assertEqual(kara.transcribed, [], "чужая речь не должна уходить в распознавание")
        self.assertEqual(kara.answered, [], "чужая речь не должна уходить в модель")
        self.assertTrue(kara.notices, "нужен нейтральный отказ пользователю")

    async def test_other_with_ignore_is_recorded_in_journal(self):
        await self.run_turn(OTHER, settings={"ignore_other_voices": True})
        body = self.read_journal()
        self.assertIn("не от хозяина", body)
        self.assertNotIn("привет", body, "расшифровки чужой речи в журнале быть не должно")

    async def test_other_without_ignore_reaches_model(self):
        kara = await self.run_turn(OTHER, settings={"ignore_other_voices": False})
        self.assertEqual(kara.answered, ["привет"], "без запрета отвечаем как обычно")

    async def test_other_without_ignore_context_marks_foreign_voice(self):
        kara = await self.run_turn(OTHER, settings={"ignore_other_voices": False})
        self.assertIn("не совпал", kara._speaker_text().lower())

    async def test_unsure_reaches_model_with_note(self):
        kara = await self.run_turn(UNSURE, score=0.5)
        self.assertEqual(kara.answered, ["привет"])
        self.assertIn("неуверенно", kara._speaker_text())

    async def test_none_behaves_exactly_as_before(self):
        kara = await self.run_turn(NONE)
        self.assertEqual(kara.answered, ["привет"])
        self.assertEqual(kara.transcribed, [str(self.tempdir / "фраза.wav")])
        self.assertEqual(kara._speaker_text(), "", "при none в промпт ничего не добавляется")
        self.assertEqual(kara.notices, [], "при none никаких лишних сообщений")

    async def test_disabled_setting_skips_identification(self):
        module = fake_module(OWNER)
        kara = self.make_kara(module, {"voice_id_enabled": False})
        reads = []
        with mock.patch.object(
            voice_tools, "read_wav_pair", lambda path: reads.append(str(path))
        ), mock.patch.object(main_mod, "remove_wav", lambda path: None):
            await kara.voice_turn(self.wav_path())
        self.assertEqual(reads, [], "выключенный модуль не должен даже читать запись")
        self.assertEqual(kara.answered, ["привет"])

    async def test_module_failure_does_not_break_turn(self):
        def boom(path):
            raise RuntimeError("чтение упало")

        kara = self.make_kara(fake_module(OWNER))
        with mock.patch.object(voice_tools, "read_wav_pair", boom), mock.patch.object(
            main_mod, "remove_wav", lambda path: None
        ):
            await kara.voice_turn(self.wav_path())
        self.assertEqual(kara.answered, ["привет"], "сбой проверки голоса не мешает ответу")
        self.assertEqual(kara._speaker, None)

    async def test_missing_module_gives_zero_delay_path(self):
        kara = self.make_kara(None)
        with mock.patch.object(main_mod, "remove_wav", lambda path: None):
            await kara.voice_turn(self.wav_path())
        self.assertEqual(kara.answered, ["привет"])
        self.assertEqual(kara._speaker_text(), "")

    async def test_slow_identification_does_not_hold_the_turn(self):
        module = fake_module(OWNER, delay=0.6)
        kara = self.make_kara(module)
        with mock.patch.object(main_mod, "VOICE_ID_TIMEOUT", 0.05), mock.patch.object(
            main_mod, "remove_wav", lambda path: None
        ):
            started = asyncio.get_running_loop().time()
            await kara.voice_turn(self.wav_path())
            spent = asyncio.get_running_loop().time() - started
        self.assertLess(spent, main_mod.VOICE_ID_TIMEOUT + 0.5, "ожидание проверки голоса ограничено пределом VOICE_ID_TIMEOUT")
        self.assertEqual(kara.answered, ["привет"], "ответ не должен теряться")

    async def test_wav_is_removed_after_refusal(self):
        removed = []
        module = fake_module(OTHER)
        kara = self.make_kara(module, {"ignore_other_voices": True})
        with mock.patch.object(main_mod, "remove_wav", removed.append):
            await kara.voice_turn(self.wav_path())
        self.assertEqual(len(removed), 1, "запись чужого голоса удаляем")

    async def test_enrollment_recording_is_not_a_command(self):
        kara = self.make_kara(fake_module(OWNER))
        kara.settings["voice_id_enabled"] = False
        kara._enroll = {"name": "Хозяин", "samples": [], "deadline": 0.0}
        kara.voice_id_instance = lambda: FakeVoiceId()
        with mock.patch.object(main_mod, "remove_wav", lambda path: None):
            await kara.voice_turn(self.wav_path())
        self.assertEqual(kara.transcribed, [], "запись для профиля не распознаём")
        self.assertEqual(kara.answered, [], "и в модель её не отправляем")
        self.assertEqual(len(kara._enroll["samples"]), 1, "запись должна попасть в профиль")

    async def test_text_turn_clears_speaker(self):
        kara = self.make_kara(fake_module(OWNER))
        kara._speaker = SimpleNamespace(verdict=OWNER, name="Хозяин", score=0.9)
        kara._user_asked = False
        kara._tools = lambda: _no_dispatcher()

        async def fake_ask_llm(*args, **kwargs):
            return "ответ"

        kara.ask_llm = fake_ask_llm

        async def fake_speak(text):
            return None

        kara.speak = fake_speak
        with mock.patch.object(main_mod, "build_attachments", lambda files: ([], [], [])):
            await kara.do_chat({"text": "привет", "files": [], "voice": False})
        self.assertIsNone(kara._speaker, "текстовый ход не про голос")
        self.assertEqual(kara._speaker_text(), "")


def _no_dispatcher():
    raise RuntimeError("диспетчер не нужен")


# --- блок в промпте -------------------------------------------------------


class PromptBlockTests(VoiceTestCase, unittest.TestCase):
    def make_llm(self, speaker="", memory=""):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.memory_provider = (lambda: memory) if memory else None
        llm.speaker_provider = (lambda: speaker) if speaker else None
        return llm

    def test_no_block_when_provider_empty(self):
        self.assertNotIn("Кто обращается", self.make_llm()._system_prompt())

    def test_block_appears_with_speaker(self):
        prompt = self.make_llm("Обращается хозяин (уверенно)")._system_prompt()
        self.assertIn("## Кто обращается", prompt)
        self.assertIn("хозяин", prompt)

    def test_block_absent_for_missing_provider(self):
        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        self.assertNotIn("Кто обращается", llm._system_prompt())

    def test_broken_provider_does_not_break_prompt(self):
        def boom():
            raise RuntimeError("нет данных")

        llm = llm_mod.Llm.__new__(llm_mod.Llm)
        llm.speaker_provider = boom
        self.assertNotIn("Кто обращается", llm._system_prompt())

    def test_owner_text_has_profile_name(self):
        kara = self.make_kara(fake_module(OWNER, name="Хозяин"))
        kara._speaker = SimpleNamespace(verdict=OWNER, name="Хозяин", score=0.88)
        text = kara._speaker_text()
        self.assertIn("Хозяин", text)
        # «Хозяин» тут был бы неправдой: профилей два, и вердикт owner означает
        # лишь «совпал с одним из сохранённых» (жалоба владельца 18.11.2026).
        self.assertNotIn("хозяин", text.lower())

    def test_unsure_text_has_score(self):
        kara = self.make_kara(fake_module(UNSURE))
        kara._speaker = SimpleNamespace(verdict=UNSURE, name="", score=0.51)
        self.assertIn("0.51", kara._speaker_text())

    def test_none_verdict_gives_empty_text(self):
        kara = self.make_kara(fake_module(NONE))
        kara._speaker = SimpleNamespace(verdict=NONE, name="", score=0.0)
        self.assertEqual(kara._speaker_text(), "")

    def test_llm_module_has_no_voice_knowledge(self):
        """llm.py остаётся транспортом: про профили и движок голоса он не знает."""
        source = Path(llm_mod.__file__).read_text(encoding="utf-8")
        for forbidden in ("voice_id", "identify_wav", "enroll", "профиль голоса"):
            self.assertFalse(forbidden in source, "llm.py знает лишнее: %s" % forbidden)


# --- настройки ------------------------------------------------------------


class VoiceSettingsTests(VoiceTestCase, unittest.TestCase):
    def test_defaults(self):
        self.assertIs(config.DEFAULTS["voice_id_enabled"], True)
        self.assertIs(config.DEFAULTS["ignore_other_voices"], False)
        self.assertLess(
            config.DEFAULTS["voice_threshold_low"], config.DEFAULTS["voice_threshold_high"]
        )

    def test_threshold_defaults_follow_voice_module(self):
        from core import voice_id

        self.assertEqual(config.DEFAULTS["voice_threshold_low"], voice_id.DEFAULT_LOW)
        self.assertEqual(config.DEFAULTS["voice_threshold_high"], voice_id.DEFAULT_HIGH)

    def test_apply_settings_accepts_flags_and_strings(self):
        merged, errors = config.apply_settings(
            {"voice_id_enabled": "нет", "ignore_other_voices": "да"}
        )
        self.assertEqual(errors, {})
        self.assertIs(merged["voice_id_enabled"], False)
        self.assertIs(merged["ignore_other_voices"], True)

    def test_apply_settings_rejects_junk_flag(self):
        merged, errors = config.apply_settings({"voice_id_enabled": "может быть"})
        self.assertIn("voice_id_enabled", errors)
        self.assertIs(merged["voice_id_enabled"], True, "значение остаётся прежним")

    def test_apply_settings_rejects_broken_thresholds(self):
        merged, errors = config.apply_settings(
            {"voice_threshold_low": 0.8, "voice_threshold_high": 0.3}
        )
        self.assertIn("voice_threshold_low", errors)
        self.assertIn("voice_threshold_high", errors)
        self.assertEqual(
            merged["voice_threshold_low"], config.DEFAULTS["voice_threshold_low"]
        )

    def test_apply_settings_rejects_non_number_threshold(self):
        _, errors = config.apply_settings({"voice_threshold_low": "много"})
        self.assertIn("voice_threshold_low", errors)

    def test_apply_settings_keeps_valid_thresholds(self):
        merged, errors = config.apply_settings(
            {"voice_threshold_low": 0.33, "voice_threshold_high": 0.55}
        )
        self.assertEqual(errors, {})
        self.assertEqual(merged["voice_threshold_low"], 0.33)
        self.assertEqual(merged["voice_threshold_high"], 0.55)

    def test_settings_survive_disk_roundtrip(self):
        merged, _ = config.apply_settings(
            {
                "voice_id_enabled": False,
                "ignore_other_voices": True,
                "voice_threshold_low": 0.4,
                "voice_threshold_high": 0.7,
            }
        )
        config.save_settings(merged)
        loaded = config.load_settings()
        self.assertIs(loaded["voice_id_enabled"], False)
        self.assertIs(loaded["ignore_other_voices"], True)
        self.assertEqual(loaded["voice_threshold_low"], 0.4)

    def test_apply_voice_settings_pushes_values(self):
        kara = self.make_kara(fake_module(NONE))
        kara.settings.update(
            {
                "voice_id_enabled": False,
                "voice_threshold_low": 0.3,
                "voice_threshold_high": 0.9,
            }
        )
        instance = FakeVoiceId()
        kara.voice_id_instance = lambda: instance
        kara.apply_voice_settings()
        self.assertIs(instance.enabled, False)
        self.assertEqual(instance.thresholds(), (0.3, 0.9))

    def test_partial_settings_do_not_raise_thresholds(self):
        """Ловушка приёмки: частичный словарь настроек не должен трогать пороги.

        Литеральные 0.6/0.75 в main.py поднимали верхнюю границу до края окна,
        и Кара переставала узнавать хозяина. Умолчания берём у модуля голоса.
        """
        kara = self.make_kara(fake_module(NONE))
        instance = FakeVoiceId()
        kara.voice_id_instance = lambda: instance
        kara.apply_voice_settings({"voice_id_enabled": True})
        self.assertEqual(instance.thresholds(), (0.45, 0.60))

    def test_thresholds_fall_back_to_voice_module_defaults(self):
        module = fake_module(NONE)
        module.DEFAULT_LOW = 0.11
        module.DEFAULT_HIGH = 0.22
        kara = self.make_kara(module)
        instance = FakeVoiceId()
        kara.voice_id_instance = lambda: instance
        kara.apply_voice_settings({})
        self.assertEqual(instance.thresholds(), (0.11, 0.22))

    def test_thresholds_fall_back_to_config_without_module(self):
        kara = self.make_kara(None)
        instance = FakeVoiceId()
        kara.voice_id_instance = lambda: instance
        kara.apply_voice_settings({"voice_id_enabled": True})
        self.assertEqual(
            instance.thresholds(),
            (
                config.DEFAULTS["voice_threshold_low"],
                config.DEFAULTS["voice_threshold_high"],
            ),
        )

    def test_real_module_defaults_are_config_defaults(self):
        """У main.py и config.py одни и те же умолчания — из voice_id, не литералы."""
        from core import voice_id

        self.assertEqual(config.DEFAULTS["voice_threshold_low"], voice_id.DEFAULT_LOW)
        self.assertEqual(config.DEFAULTS["voice_threshold_high"], voice_id.DEFAULT_HIGH)
        kara = main_mod.Kara.__new__(main_mod.Kara)
        kara.settings = dict(config.DEFAULTS)
        low, high = kara._voice_thresholds({})
        self.assertEqual((low, high), (voice_id.DEFAULT_LOW, voice_id.DEFAULT_HIGH))

    def test_apply_voice_settings_survives_broken_module(self):
        kara = self.make_kara(None)
        kara.apply_voice_settings()  # не бросает и не мешает старту

    def test_disabled_module_does_not_break_start(self):
        kara = self.make_kara(fake_module(NONE), {"voice_id_enabled": False})
        kara.apply_voice_settings()
        self.assertIs(kara.voice_id_instance().enabled, False)


# --- инструмент voice_profile --------------------------------------------


class VoiceToolTests(VoiceTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.module = fake_module(NONE)
        self.instance = FakeVoiceId()
        self.module.VoiceId = lambda **kwargs: self.instance
        self.patcher = mock.patch.object(voice_tools, "voice_module", lambda: self.module)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_registration(self):
        voice_tools.register_voice()
        from core.tools import REGISTRY

        spec = REGISTRY.get("voice_profile")
        self.assertIsNotNone(spec, "инструмент не зарегистрирован")
        self.assertEqual(spec.mode, "read")
        self.assertEqual(spec.category, "voice")
        self.assertEqual(spec.handler, voice_tools.voice_profile)
        voice_tools.register_voice()  # повторный вызов безопасен

    def test_status_on_empty_set(self):
        text = voice_tools.voice_profile({"action": "status"})
        self.assertIn("Профилей нет", text)
        self.assertIn("Пороги", text)

    def test_status_with_profiles(self):
        self.instance._profiles = [
            {"name": "Хозяин", "samples": 3, "created": "2026-11-06T08:00:00+03:00"}
        ]
        text = voice_tools.voice_profile({"action": "status"})
        self.assertIn("Хозяин", text)
        self.assertIn("3 зап", text)

    def test_status_reports_unavailable_engine(self):
        self.instance.fail_ready = "Движок голоса недоступен."
        self.assertIn("Движок", voice_tools.voice_profile({"action": "status"}))

    def test_list_empty_and_filled(self):
        self.assertEqual(voice_tools.voice_profile({"action": "list"}), "Записанных голосов нет.")
        self.instance._profiles = [
            {"name": "Хозяин", "samples": 3, "created": "2026-11-06T08:00:00+03:00"}
        ]
        self.assertIn("Хозяин", voice_tools.voice_profile({"action": "list"}))

    def test_forget(self):
        self.instance._profiles = [
            {"name": "Хозяин", "samples": 3, "created": "2026-11-06T08:00:00+03:00"}
        ]
        text = voice_tools.voice_profile({"action": "forget"})
        self.assertIn("Забыла голос", text)
        self.assertEqual(self.instance.profiles(), [])

    def test_forget_unknown_name_answers_kindly(self):
        text = voice_tools.voice_profile({"action": "forget", "name": "Гость"})
        self.assertIn("нет", text.lower())

    def test_enroll_file_builds_profile(self):
        paths = [str(write_wav(self.tempdir / ("проба%d.wav" % index))) for index in range(3)]
        text = voice_tools.voice_profile(
            {"action": "enroll_file", "name": "Хозяин", "paths": paths}
        )
        self.assertIn("Запомнила голос", text)
        self.assertEqual(self.instance.enrolled, [("Хозяин", 3)])

    def test_enroll_file_defaults_name(self):
        paths = [str(write_wav(self.tempdir / "проба.wav"))]
        voice_tools.voice_profile({"action": "enroll_file", "paths": paths})
        self.assertEqual(self.instance.enrolled[0][0], voice_tools.DEFAULT_NAME)

    def test_enroll_file_without_paths(self):
        text = voice_tools.voice_profile({"action": "enroll_file"})
        self.assertIn("wav", text)

    def test_enroll_file_with_broken_file(self):
        broken = self.tempdir / "битый.wav"
        broken.write_bytes(b"\x00\x01not-a-wave\xff")
        text = voice_tools.voice_profile({"action": "enroll_file", "paths": [str(broken)]})
        self.assertIn("Не смогла прочитать", text)

    def test_enroll_file_engine_error_is_human(self):
        self.instance.fail_enroll = "Нужна хотя бы одна запись голоса."
        text = voice_tools.voice_profile(
            {"action": "enroll_file", "paths": [str(write_wav(self.tempdir / "проба.wav"))]}
        )
        self.assertIn("Голос не сохранён", text)
        self.assertIn("запись голоса", text)

    def test_enroll_asks_core(self):
        asked = []
        voice_tools.set_core(
            SimpleNamespace(
                settings={"ptt_key": "f9", "voice_id_enabled": True},
                start_voice_enrollment=lambda name: asked.append(name) or "Начала запись",
            )
        )
        text = voice_tools.voice_profile({"action": "enroll", "name": "Хозяин"})
        self.assertIn("Начала запись", text)
        self.assertEqual(asked, ["Хозяин"])

    def test_enroll_without_core(self):
        voice_tools.set_core(None)
        text = voice_tools.voice_profile({"action": "enroll"})
        self.assertIn("недоступна", text.lower())

    def test_unknown_action_is_explained(self):
        text = voice_tools.voice_profile({"action": "спеть"})
        self.assertIn("status", text)

    def test_broken_arguments_do_not_break_tool(self):
        for args in (None, [], "строка", 42):
            with self.subTest(args=args):
                self.assertTrue(voice_tools.voice_profile(args))

    def test_tool_without_voice_module(self):
        with mock.patch.object(voice_tools, "voice_module", _no_module):
            text = voice_tools.voice_profile({"action": "status"})
        self.assertEqual(text, voice_tools.UNAVAILABLE)

    def test_tool_never_raises_on_engine_problems(self):
        def boom():
            raise RuntimeError("движок упал")

        with mock.patch.object(voice_tools, "voice_module", boom):
            self.assertTrue(voice_tools.voice_profile({"action": "list"}))


# --- окно настроек --------------------------------------------------------


class VoiceSettingsUiTests(VoiceTestCase, unittest.IsolatedAsyncioTestCase):
    def make_tray_kara(self):
        """Кадр для окна настроек: иконка трея больше не нужна, но пусть будет."""
        import shutil

        icon_dir = self.project / "assets" / "icon"
        icon_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(
            _kara_testbase.PROJECT_ROOT / "assets" / "icon" / "tray_icon.png",
            icon_dir / "tray_icon.png",
        )
        kara = self.make_kara(fake_module(NONE))
        kara.llm = SimpleNamespace(cleared=0)
        kara._events = asyncio.Queue()
        kara._dispatcher = None
        instance = FakeVoiceId()
        kara.voice_id_instance = lambda: instance
        kara.voice_instance = instance
        return kara

    async def test_voice_handlers_live_in_settings_ui(self):
        """Голос переехал из трея в окно «Настройки…»: обработчики на месте."""
        from core import settings_ui

        for name in (
            "do_toggle_voice",
            "do_toggle_ignore",
            "do_show_voices",
            "do_forget_voices",
            "apply_thresholds",
        ):
            self.assertTrue(callable(getattr(settings_ui, name)), name)
        self.assertIn("Голос", [title for title, _ in settings_ui.TABS])

    async def test_toggle_enabled(self):
        from core import settings_ui

        kara = self.make_tray_kara()
        settings_ui.do_toggle_voice(kara, asyncio.get_running_loop())
        await asyncio.sleep(0.05)
        self.assertIs(kara.settings["voice_id_enabled"], False)
        self.assertIn("голос", " ".join(kara.bridge.notes()).lower())
        self.assertIs(config.load_settings()["voice_id_enabled"], False)

    async def test_toggle_ignore(self):
        from core import settings_ui

        kara = self.make_tray_kara()
        settings_ui.do_toggle_ignore(kara, asyncio.get_running_loop())
        await asyncio.sleep(0.05)
        self.assertIs(kara.settings["ignore_other_voices"], True)

    async def test_show_profiles_sends_window_block(self):
        from core import settings_ui

        kara = self.make_tray_kara()
        kara.voice_instance._profiles = [
            {"name": "Хозяин", "samples": 3, "created": "2026-11-06T08:00:00+03:00"}
        ]
        settings_ui.do_show_voices(kara, asyncio.get_running_loop())
        await asyncio.sleep(0.1)
        blocks = [item for item in kara.bridge.sent if item.get("type") == "chat_show"]
        self.assertTrue(blocks, "список профилей не ушёл в окно")
        self.assertIn("Хозяин", blocks[-1]["text"])
        self.assertIn("voice", blocks[-1]["text"], "нужен путь к каталогу профилей")

    async def test_forget_asks_confirmation_and_deletes(self):
        from core import settings_ui

        kara = self.make_tray_kara()
        kara.voice_instance._profiles = [
            {"name": "Хозяин", "samples": 3, "created": "2026-11-06T08:00:00+03:00"}
        ]
        with mock.patch.object(settings_ui, "ask_yes_no", lambda *a: True), mock.patch(
            "threading.Thread", ImmediateThread
        ):
            settings_ui.do_forget_voices(kara, asyncio.get_running_loop())
        self.assertEqual(kara.voice_instance.forgotten, ["Хозяин"])

    async def test_forget_declined_keeps_profile(self):
        from core import settings_ui

        kara = self.make_tray_kara()
        kara.voice_instance._profiles = [
            {"name": "Хозяин", "samples": 3, "created": "2026-11-06T08:00:00+03:00"}
        ]
        with mock.patch.object(settings_ui, "ask_yes_no", lambda *a: False), mock.patch(
            "threading.Thread", ImmediateThread
        ):
            settings_ui.do_forget_voices(kara, asyncio.get_running_loop())
        self.assertEqual(kara.voice_instance.forgotten, [])
        self.assertEqual(len(kara.voice_instance.profiles()), 1)

    async def test_forget_without_profiles_is_quiet(self):
        from core import settings_ui

        kara = self.make_tray_kara()
        with mock.patch("threading.Thread", ImmediateThread):
            settings_ui.do_forget_voices(kara, asyncio.get_running_loop())
        await asyncio.sleep(0.05)
        self.assertEqual(kara.voice_instance.forgotten, [])

    async def test_settings_ui_survives_missing_voice_module(self):
        from core import settings_ui

        kara = self.make_tray_kara()
        kara.voice_id_instance = _no_module
        settings_ui.do_show_voices(kara, asyncio.get_running_loop())
        await asyncio.sleep(0.1)
        blocks = [item for item in kara.bridge.sent if item.get("type") == "chat_show"]
        self.assertTrue(blocks)


if __name__ == "__main__":
    unittest.main()
