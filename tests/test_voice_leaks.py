"""Биометрия голоса не уходит наружу ни одним путём.

Проверки появились после находки core-security (аудит task-24): профиль голоса —
это JSON с вектором, и он утекал в модель двумя путями:

* как вложение в чате (core/chatcontent.py считает `.json` текстовым файлом, а
  denylist и скан на `sk-`-ключи профиль не отсекают) — то есть вектор уезжал на
  сервер модели;
* как файл, прочитанный инструментом ядра (`read_file`): каталог данных лежит вне
  рабочей папки, и разрешение «выход из папки» открывало профиль модели.

Владелец просил прямо: «отпечатки голоса никуда не отправлять». Поэтому закрыты
оба пути: вложение отсекается, а каталог профилей закрыт в guard так же, как
системные папки, — разрешение его не открывает.
"""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _kara_testbase  # noqa: E402

from core import chatcontent  # noqa: E402
from core import paths  # noqa: E402
from core.tools import guard  # noqa: E402
from core.tools.registry import MODE_SANDBOX  # noqa: E402


def _profile_json() -> str:
    return json.dumps(
        {
            "name": "Хозяин",
            "dim": 192,
            "vector": [round(0.01 * i, 4) for i in range(192)],
            "samples": 3,
            "created": "2026-11-06T08:37:50+03:00",
            "engine": "onnx",
        },
        ensure_ascii=False,
    )


class AttachmentLeakTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Профиль не должен попадать в список вложений — это и есть отправка модели."""

    def _voice_file(self, name: str = "Хозяин.json") -> Path:
        folder = Path(self.data) / "voice"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        target.write_text(_profile_json(), encoding="utf-8")
        return target

    def test_profile_in_voice_dir_is_not_attached(self):
        target = self._voice_file()
        texts, images, notes = chatcontent.build_attachments([target])
        self.assertEqual(texts, [], "профиль голоса ушёл в текст вложения")
        self.assertEqual(images, [])
        self.assertTrue(notes, "пользователь не получил объяснения")
        self.assertIn("профил", " ".join(notes).lower())
        for note in notes:
            self.assertNotIn("0.01", note)

    def test_profile_copy_outside_voice_dir_is_not_attached(self):
        # Копию профиля могли унести из каталога данных: узнаём по содержимому.
        copy = Path(self.tmp) / "бэкап.json"
        copy.write_text(_profile_json(), encoding="utf-8")
        texts, _, notes = chatcontent.build_attachments([copy])
        self.assertEqual(texts, [], "копия профиля ушла в текст вложения")
        self.assertIn("профил", " ".join(notes).lower())

    def test_ordinary_json_still_attached(self):
        # Обычный json (без вектора) обязан отправляться как раньше.
        plain = Path(self.tmp) / "настройки.json"
        plain.write_text('{"тема": "тёмная", "размер": 14}', encoding="utf-8")
        texts, _, notes = chatcontent.build_attachments([plain])
        self.assertEqual(len(texts), 1, "сломался обычный json: %r" % (notes,))
        self.assertIn("настройки.json", texts[0])

    def test_json_with_vector_but_no_dim_is_not_biometry(self):
        # Вектор без размерности — это не наш профиль (мало ли какой json).
        other = Path(self.tmp) / "данные.json"
        other.write_text('{"vector": [1, 2, 3]}', encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([other])
        self.assertEqual(len(texts), 1)

    def test_short_vector_is_not_biometry(self):
        other = Path(self.tmp) / "короткий.json"
        other.write_text('{"dim": 3, "vector": [1, 2, 3]}', encoding="utf-8")
        texts, _, _ = chatcontent.build_attachments([other])
        self.assertEqual(len(texts), 1)


class GuardBiometryTests(_kara_testbase.KaraTestCase, unittest.TestCase):
    """Второй рубеж: инструмент ядра не читает профиль даже с разрешением."""

    def _voice_file(self) -> Path:
        folder = Path(self.data) / "voice"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "Хозяин.json"
        target.write_text(_profile_json(), encoding="utf-8")
        return target

    def test_read_refused_even_with_permission(self):
        target = self._voice_file()
        with self.assertRaises(guard.GuardError) as ctx:
            guard.check_path(target, MODE_SANDBOX, self.tmp, allow_outside=True)
        self.assertIn("биометрия", str(ctx.exception))

    def test_read_refused_without_permission(self):
        target = self._voice_file()
        with self.assertRaises(guard.GuardError):
            guard.check_path(target, MODE_SANDBOX, self.tmp)

    def test_write_refused_too(self):
        target = self._voice_file()
        with self.assertRaises(guard.GuardError):
            guard.check_path(target, MODE_SANDBOX, self.tmp, write=True, allow_outside=True)

    def test_model_file_in_same_dir_is_closed_as_well(self):
        # В каталоге данных лежит и модель: её тоже незачем читать инструментом.
        folder = Path(self.data) / "voice"
        folder.mkdir(parents=True, exist_ok=True)
        model = folder / "ecapa.onnx"
        model.write_bytes(b"weights")
        with self.assertRaises(guard.GuardError):
            guard.check_path(model, MODE_SANDBOX, self.tmp, allow_outside=True)

    def test_ordinary_outside_file_still_opens_with_permission(self):
        # Регресс: разрешение пользователя по-прежнему открывает обычные пути.
        outside = Path(self.tmp) / "обычный.txt"
        outside.write_text("привет", encoding="utf-8")
        resolved = guard.check_path(outside, MODE_SANDBOX, self.tmp, allow_outside=True)
        self.assertEqual(resolved.name, "обычный.txt")

    def test_voice_dir_boundary_is_exact(self):
        # Похожий каталог (voice2) закрывать нельзя — иначе сломаем обычную работу.
        other = Path(self.data) / "voice2"
        other.mkdir(parents=True, exist_ok=True)
        target = other / "обычный.json"
        target.write_text("{}", encoding="utf-8")
        resolved = guard.check_path(target, MODE_SANDBOX, self.tmp, allow_outside=True)
        self.assertEqual(resolved.name, "обычный.json")


class VoiceFilesAreNotInRepo(unittest.TestCase):
    """Профилей и модели в репозитории быть не должно (биометрия не в git)."""

    def test_gitignore_covers_voice_model_and_samples(self):
        root = Path(__file__).resolve().parent.parent
        text = (root / ".gitignore").read_text(encoding="utf-8")
        for pattern in ("voice/*.onnx", "voice/*.onnx.data", ".voice-samples/", ".build-voice/"):
            self.assertIn(pattern, text, "нет правила .gitignore: %s" % pattern)

    def test_data_dir_is_outside_repo(self):
        # Каталог данных — в %LOCALAPPDATA%, а не в проекте: профили не попадают
        # ни в репозиторий, ни в архивы проекта.
        root = Path(__file__).resolve().parent.parent
        self.assertNotIn(str(root).lower(), str(paths.DATA_DIR).lower())


if __name__ == "__main__":
    unittest.main()
