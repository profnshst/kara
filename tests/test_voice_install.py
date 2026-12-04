# -*- coding: utf-8 -*-
"""Установка локального голоса «из коробки»: uv едет вместе с Карой.

Живая жалоба владельца 02.12.2026: у людей локальный голос не поднимался —
«нет компонентов Python». Причина: у комплектного Python Кары вырезан модуль
venv (проверено: `python -m venv` → «No module named venv»), поэтому на машине
без своего Python установка падала. Теперь в поставку идёт uv: он сам скачивает
нужный CPython 3.12, создаёт окружение и ставит пакеты.
"""

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class VoiceInstallUvTests(unittest.TestCase):
    def read(self, rel: str) -> str:
        return (ROOT / rel).read_text(encoding="utf-8-sig")

    def test_install_script_accepts_uv_path(self):
        text = self.read("voice-local/install.ps1")
        self.assertIn("[string]$UvPath", text, "install.ps1 не принимает путь к uv")
        self.assertIn("venv --python 3.12 --seed", text, "окружение создаётся не через uv")
        self.assertIn(
            "pip install --python $script:VoicePython",
            text,
            "пакеты ставятся не через uv",
        )

    def test_install_script_works_without_own_python(self):
        """Нет Python на машине, но есть uv — установка обязана идти дальше."""
        text = self.read("voice-local/install.ps1")
        self.assertIn(
            "if (-not $python -and -not $script:Uv)",
            text,
            "нет ветки «uv вместо своего Python»: снова упадёт без Python",
        )
        self.assertIn("function Find-Uv", text, "нет поиска uv")
        self.assertIn("$script:Uv", text, "uv не запоминается в скрипте")

    def test_installer_passes_uv_path(self):
        text = self.read("installer/kara.iss")
        self.assertEqual(
            text.count('-UvPath ""{app}\\tools\\uv.exe""'),
            2,
            "обе ветки запуска (pwsh и powershell) должны передавать uv из поставки",
        )

    def test_build_stages_uv(self):
        text = self.read("build.ps1")
        self.assertIn("uv.exe", text, "сборка не кладёт uv в поставку")
        self.assertIn("tools", text, "нет папки tools в поставке")
        self.assertIn("uv-x86_64-pc-windows-msvc.zip", text, "нет запасного скачивания uv")

    def test_verify_stage_requires_uv(self):
        text = self.read("scripts/verify_stage.ps1")
        self.assertIn("tools\\uv.exe", text, "проверка стенда не требует uv")

    def test_install_script_keeps_bom(self):
        """BOM обязателен: PowerShell 5.1 без него читает кириллицу как cp1251."""
        raw = (ROOT / "voice-local" / "install.ps1").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "install.ps1 потерял BOM")


class VoiceTorchChoiceTests(unittest.TestCase):
    """Без видеокарты NVIDIA не тянем 2,5 ГБ CUDA: ставим сборку для процессора."""

    def read(self, rel: str) -> str:
        return (ROOT / rel).read_text(encoding="utf-8-sig")

    def test_install_script_can_choose_torch_build(self):
        text = self.read("voice-local/install.ps1")
        self.assertIn("[ValidateSet('auto', 'cuda', 'cpu')][string]$Torch", text)
        self.assertIn("function Test-NvidiaGpu", text, "нет определения видеокарты")
        self.assertIn("nvidia-smi", text, "нет проверки через nvidia-smi")
        self.assertIn("Win32_VideoController", text, "нет проверки через список устройств")

    def test_cuda_index_only_when_needed(self):
        text = self.read("voice-local/install.ps1")
        self.assertIn(
            "$torchIndex = if ($useCuda) { 'https://download.pytorch.org/whl/cu126' } else { '' }",
            text,
            "индекс CUDA должен подставляться только для сборки с CUDA",
        )
        self.assertIn("~200 МБ", text, "нет честного размера сборки для процессора")
        self.assertIn("медленным", text, "нет предупреждения о медленной работе без видеокарты")

    def test_stt_model_is_prefetched(self):
        script = ROOT / "installer" / "app_scripts" / "prepare_stt.py"
        self.assertTrue(script.is_file(), "нет скрипта предзагрузки распознавания")
        text = script.read_text(encoding="utf-8")
        self.assertIn("snapshot_download", text)
        self.assertIn("Systran/faster-whisper-small", text, "не та модель, что берёт ядро")

    def test_installer_runs_stt_prefetch(self):
        text = self.read("installer/kara.iss")
        self.assertIn("prepare_stt.py", text, "установщик не готовит распознавание")
        self.assertIn("Подготовить распознавание речи", text, "нет понятной подписи задачи")


class VoicePacingTests(unittest.TestCase):
    """Компонент ловит «тараторящую» выборку модели и повторяет синтез.

    Замер 03.12.2026: один и тот же текст F5 озвучивает то 13,4 с, то 17,2 с
    (±12 %) — темп выбирается случайно. Владелец слышит это как «иногда
    тараторит на длинных ответах».
    """

    def read(self, rel: str) -> str:
        return (ROOT / rel).read_text(encoding="utf-8-sig")

    def test_component_retries_fast_samples(self):
        text = self.read("voice-local/server.py")
        self.assertIn("CHARS_PER_SECOND", text, "нет оценки обычного темпа")
        self.assertIn("PACING_RETRIES", text, "нет ограничения на повторы")
        self.assertIn("темп вышел быстрым", text, "повтор не логируется")
        self.assertIn("while (", text, "нет цикла повторного синтеза")

    def test_component_returns_spoken_text(self):
        text = self.read("voice-local/server.py")
        self.assertIn("last_spoken_text", text, "служба не отдаёт прозвучавший текст")
        self.assertIn("X-Spoken-B64", text, "нет заголовка с прозвучавшим текстом")

    def test_core_reads_spoken_text(self):
        text = self.read("core/tts.py")
        self.assertIn("X-Spoken-B64", text, "ядро не читает прозвучавший текст")
        self.assertIn("mark_text = getattr(client, \"last_spoken_text\"", text)


class UvSelfDownloadTests(unittest.TestCase):
    """uv должен СКАЧИВАТЬСЯ, если его нет: иначе нужен свой Python.

    Живой случай 04.12.2026: владелец на другом компьютере ставил компоненты
    Python руками, чтобы заработал локальный голос. Значит цепочка «uv нет →
    нужен Python» — это и есть та поломка «из коробки».
    """

    def read(self, rel: str) -> str:
        return (ROOT / rel).read_text(encoding="utf-8-sig")

    def test_installer_downloads_uv_when_missing(self):
        text = self.read("voice-local/install.ps1")
        self.assertIn("function Get-Uv", text, "нет скачивания uv")
        self.assertIn("uv-x86_64-pc-windows-msvc.zip", text, "не тот источник uv")
        self.assertIn("$script:Uv = Get-Uv -Into $Dir", text, "скачивание не подключено")

    def test_uv_is_tried_before_python(self):
        text = self.read("voice-local/install.ps1")
        uv_at = text.find("$script:Uv = Find-Uv -Hint $UvPath")
        py_at = text.find("$python = Find-Python -Hint $Python -Bundled $BundledPython")
        self.assertGreater(uv_at, 0)
        self.assertGreater(py_at, 0)
        self.assertLess(uv_at, py_at, "Python ищется раньше uv — снова потребуется свой Python")

    def test_download_failure_does_not_break_install(self):
        """Не скачалось — просто идём дальше искать Python, а не падаем."""
        text = self.read("voice-local/install.ps1")
        self.assertIn("uv скачать не удалось", text)


if __name__ == "__main__":
    unittest.main()

    unittest.main()
