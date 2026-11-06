import asyncio
import base64
import os
import subprocess
import threading
import winreg

from . import log, paths
from .apikey import prompt_and_apply
from .version import VERSION

_log = log.get("kara.tray")

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "Kara"
#: Контакт автора в «О программе». Пусто по умолчанию: установщик передают другим
#: людям, и личный адрес в поставке не нужен. Впишите сюда строку — она появится
#: в «О программе» сама (см. contact_line()).
AUTHOR_EMAIL = ""
ABOUT_TITLE = "О программе — Кара"


def contact_line() -> str:
    """Строка с контактом для «О программе» (пустая, если контакт не задан)."""
    return "\n\nПо всем вопросам пишите: %s" % AUTHOR_EMAIL if AUTHOR_EMAIL else ""


def autostart_command() -> str:
    """Команда автозапуска — через скрытый стартер, а не powershell.exe напрямую.

    powershell.exe — консольная программа, и её консоль в Windows 11 отдаётся
    Windows Terminal: ключ «-WindowStyle Hidden» такое окно НЕ скрывает, поэтому
    при автозапуске рядом с Карой появлялось окно командной строки (жалоба
    владельца 06.11.2026). Стартер kara_launch.vbs запускает скрипт со скрытым
    окном. Путь не зашит: при переносе папки пункт «Автозапуск» надо переключить
    заново, но в реестр попадёт актуальный путь.
    """
    root = paths.PROJECT_ROOT
    script = root / "scripts" / "start_kara.ps1"
    starter = root / "scripts" / "kara_launch.vbs"
    if starter.is_file():
        return 'wscript.exe //B //Nologo "%s" "%s"' % (starter, script)
    return (
        "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden "
        '-File "' + str(script) + '"'
    )


def build_about_text(s: dict | None = None) -> str:
    if s is None:
        from .config import load_settings

        s = load_settings()
    ptt = str(s.get("ptt_key", "f9")).upper()
    see = str(s.get("see_hotkey", "f10")).upper()
    clip = str(s.get("clip_hotkey", "f8")).upper()
    chat = str(s.get("chat_key", "c")).upper()
    from .config import MOUSE_PTT_LABELS

    try:
        mouse = MOUSE_PTT_LABELS.get(int(s.get("ptt_mouse", 0) or 0), MOUSE_PTT_LABELS[0])
    except (TypeError, ValueError):
        mouse = MOUSE_PTT_LABELS[0]
    return (
        "Кара, версия %s — голосовой ассистент в стиле Detroit: Become Human.\n\n"
        "Аватар-андроид живёт на рабочем столе: слушает голос и отвечает вслух,\n"
        "смотрит на экран, ищет в интернете, читает файлы, ссылки и буфер обмена,\n"
        "ставит напоминания и ведёт текстовый диалог.\n\n"
        "Глобальные клавиши:\n"
        "  %s (удерживать) — говорить с Карой\n"
        "  %s — показать экран (снимок приложится к следующему вопросу)\n"
        "  %s — объяснить то, что скопировано в буфер обмена\n"
        "  Ctrl+Alt+K — показать или скрыть аватар\n"
        "  Микрофон мышью: %s (настраивается в «Настройке…»)\n\n"
        "Клавиша диалога (%s) работает, только когда окно Кары активно —\n"
        "чтобы не перехватывать набор текста в других приложениях.\n\n"
        "Меню в трее:\n"
        "  «Показать» / «Скрыть» — управляют аватаром.\n"
        "  «Диалог с Карой…» — открыть окно чата в любой момент (глобально).\n"
        "  В окне чата: текст, ссылки, картинки и текстовые файлы\n"
        "  (перетащить или вставить картинку по Ctrl+V).\n"
        "  Кара сама открывает это окно, когда хочет показать ссылки\n"
        "  или длинный текст: адреса в окне кликабельны.\n"
        "  Ответы приходят в окно аватара, озвучку можно отключить.\n"
        "  «Очистить историю» — Кара забывает предыдущий диалог.\n"
        "  «Автозапуск» — стартовать Кару вместе с Windows.\n"
        "  «API-ключ…» — подключение к ZvenoAI.\n"
        "  «Настройка…» — клавиши, кнопка мыши для микрофона и громкость.\n"
        "  «О программе…» — этот текст.\n\n"
        "В окне аватара:\n"
        "  G — андроид-стиль · -/= — бледность · [/] — яркость · M — режим\n"
        "  H — скрыть · B — подложка · Esc — выход\n"
        "  Ctrl+Alt+тащить — переместить · Ctrl+Alt+колесо — зум\n\n"
        "Индикация на груди:\n"
        "  Синий — ждёт · Бирюзовый — слушает голос\n"
        "  Оранжевый — думает · Фиолетовый — говорит\n"
        "  Голубой — смотрит на экран · Салатовый — ищет в интернете\n"
        "  Красный — ошибка\n\n"
        "Файлы настроек:\n"
        "  .env — ключ API, модели, голос\n"
        "  preview\\settings.cfg — окно, яркость, бледность\n"
        "  settings.json — клавиши и громкость (редактируется в «Настройке…»)\n"
        "  история диалога и логи — в каталоге данных пользователя\n\n"
        "Память Кары:\n"
        "  долгосрочная — memory.md в каталоге данных (можно править руками);\n"
        "  пункты трея «Что Кара помнит…» и «Очистить память».\n\n"
        "Документы и браузер:\n"
        "  Кара читает docx, pdf, xlsx и текст, создаёт документы Word и PDF,\n"
        "  правит Word в копии и работает в браузере Edge (с подтверждениями)."
        "%s"
    ) % (VERSION, ptt, see, clip, mouse, chat, contact_line())


def show_about(s: dict | None = None) -> None:
    text = build_about_text(s)
    # Контакт автора может быть пустым (личный адрес в поставке не нужен):
    # тогда строка про «пишите» просто не появляется.
    ps = _ABOUT_PS.replace(
        "%TEXT%", (text + contact_line()).replace("\n", "\r\n")
    ).replace("%EMAIL%", AUTHOR_EMAIL)
    b64 = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    try:
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-EncodedCommand",
                b64,
            ],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return
    except Exception:
        pass
    import ctypes

    ctypes.windll.user32.MessageBoxW(0, text + contact_line(), ABOUT_TITLE, 0x40)


def _message_box(title: str, text: str) -> None:
    """Сообщение пользователю средствами Win32 — работает и без tkinter."""
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, text, title, 0x00040030)  # TOPMOST|WARNING
    except Exception:
        _log.warning("Не удалось показать сообщение «%s»: %s", title, text)


def _settings_unavailable(error) -> None:
    _log.warning("Окно настроек недоступно: %s", error)
    _message_box(
        "Настройка — Кара",
        "Не удалось открыть окно настроек: в этой сборке нет tkinter.\n"
        "Клавиши и громкость можно задать в settings.json (каталог данных Kara).\n\n"
        "Техническая причина: %s" % error,
    )


def _ask_yes_no(title: str, text: str) -> bool:
    """Подтверждение пользователя перед необратимым действием.

    Без tkinter идём в Win32; если и это не вышло — отвечаем «нет»: удалять
    профиль голоса молча, «раз не спросили», нельзя.
    """
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            return bool(messagebox.askyesno(title, text, parent=root))
        finally:
            root.destroy()
    except Exception as e:  # noqa: BLE001 — tkinter может отсутствовать в сборке
        _log.warning("Диалог подтверждения недоступен: %s", e.__class__.__name__)
    try:
        import ctypes

        flags = 0x00000004 | 0x00000020 | 0x00040000  # YESNO | ICONQUESTION | TOPMOST
        return ctypes.windll.user32.MessageBoxW(0, text, title, flags) == 6  # IDYES
    except Exception:  # noqa: BLE001
        return False


def _run_guarded(name: str, func, *args) -> None:
    """Выполняет обработчик меню в потоке, но не глотает ошибки молча.

    Раньше исключение в потоке (например отсутствие tkinter) означало, что пункт
    меню просто ничего не делает — со стороны это выглядело как «не открывается».
    """
    def runner() -> None:
        try:
            func(*args)
        except Exception as e:  # noqa: BLE001 — нужен любой сбой пункта меню
            _log.exception("Пункт меню «%s» завершился ошибкой", name)
            _message_box("Кара — %s" % name, "Не получилось выполнить: %s" % e)

    threading.Thread(target=runner, daemon=True).start()


def open_settings(kara, loop) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox, ttk
    except Exception as e:  # noqa: BLE001 — tkinter может отсутствовать в сборке
        _settings_unavailable(e)
        return

    from .config import MOUSE_PTT_LABELS, MOUSE_PTT_VALUES, apply_settings

    cur = dict(kara.settings)
    fkeys = [f"F{i}" for i in range(1, 13)]
    letters = [c.upper() for c in "acdefijklmnopqrstuvwxyz"]
    mouse_labels = [MOUSE_PTT_LABELS[4], MOUSE_PTT_LABELS[5], MOUSE_PTT_LABELS[0]]
    rows = [
        ("Голос (удерживать)", "ptt_key", fkeys),
        ("Показать экран", "see_hotkey", fkeys),
        ("Объяснить буфер", "clip_hotkey", fkeys),
        ("Диалог (в окне Кары)", "chat_key", letters),
        ("Микрофон мышью", "ptt_mouse", mouse_labels),
    ]

    root = tk.Tk()
    root.title("Настройка — Кара")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    frm = ttk.Frame(root, padding=16)
    frm.grid(row=0, column=0, sticky="nsew")

    vars_ = {}
    for i, (label, field, values) in enumerate(rows):
        ttk.Label(frm, text=label + ":").grid(row=i, column=0, sticky="w", pady=4)
        if field == "ptt_mouse":
            try:
                initial = MOUSE_PTT_LABELS[int(cur.get(field, 0) or 0)]
            except (KeyError, TypeError, ValueError):
                initial = MOUSE_PTT_LABELS[0]
        else:
            initial = str(cur.get(field, "")).upper()
        var = tk.StringVar(value=initial)
        box = ttk.Combobox(
            frm, textvariable=var, values=values, state="readonly", width=12
        )
        box.grid(row=i, column=1, sticky="e", pady=4)
        vars_[field] = var

    r = len(rows)
    ttk.Label(
        frm,
        text="Кнопки 4 и 5 — это боковые кнопки мыши («назад»/«вперёд»);\n"
             "если они заняты в браузере, оставьте «Выкл».",
        foreground="#666666",
        justify="left",
    ).grid(row=r, column=0, columnspan=3, sticky="w", pady=(6, 0))
    r += 1

    ttk.Label(frm, text="Громкость голоса:").grid(
        row=r, column=0, sticky="w", pady=(10, 4)
    )
    vol_var = tk.DoubleVar(
        value=min(max(float(cur.get("tts_volume", 0.8)), 0.0), 1.0) * 100.0
    )
    vol_lbl = ttk.Label(frm, text="%d%%" % round(vol_var.get()))
    vol_lbl.grid(row=r, column=2, padx=(8, 0))

    def _vol(_v=None) -> None:
        vol_lbl.configure(text="%d%%" % round(vol_var.get()))

    ttk.Scale(frm, from_=0, to=100, orient="horizontal", variable=vol_var, command=_vol).grid(
        row=r, column=1, sticky="ew", pady=(10, 4)
    )
    frm.columnconfigure(1, weight=1)

    btns = ttk.Frame(frm)
    btns.grid(row=r + 1, column=0, columnspan=3, pady=(16, 0), sticky="e")

    def save() -> None:
        patch = {
            "ptt_key": vars_["ptt_key"].get().lower(),
            "see_hotkey": vars_["see_hotkey"].get().lower(),
            "clip_hotkey": vars_["clip_hotkey"].get().lower(),
            "chat_key": vars_["chat_key"].get().lower(),
            "tts_volume": round(vol_var.get() / 100.0, 2),
            "ptt_mouse": MOUSE_PTT_VALUES.get(vars_["ptt_mouse"].get(), 0),
        }
        _, errors = apply_settings(patch, kara.settings)
        if errors:
            messagebox.showerror("Настройка — Кара", "\n".join(errors.values()), parent=root)
            return
        asyncio.run_coroutine_threadsafe(
            kara.handle_gui({"type": "save_settings", "settings": patch}), loop
        )
        root.destroy()

    ttk.Button(btns, text="Сохранить", command=save).pack(side="left", padx=4)
    ttk.Button(btns, text="Отмена", command=root.destroy).pack(side="left", padx=4)
    root.mainloop()


_ABOUT_PS = r"""
Add-Type -AssemblyName System.Windows.Forms | Out-Null
Add-Type -AssemblyName System.Drawing | Out-Null
$form = New-Object System.Windows.Forms.Form
$form.Text = 'О программе — Кара'
$form.StartPosition = 'CenterScreen'
$form.TopMost = $true
$form.BackColor = [System.Drawing.Color]::FromArgb(247, 247, 249)
$form.FormBorderStyle = 'FixedDialog'
$form.Font = New-Object System.Drawing.Font('Segoe UI', 10)
$link = New-Object System.Windows.Forms.LinkLabel
$link.Text = '%EMAIL%'
$link.AutoSize = $false
$link.Height = 36
$link.Dock = 'Bottom'
$link.TextAlign = 'MiddleCenter'
$link.LinkBehavior = 'AlwaysUnderline'
$link.LinkColor = [System.Drawing.Color]::FromArgb(10, 88, 202)
$link.Add_Click({ Start-Process ('mailto:' + $link.Text) })
$text = New-Object System.Windows.Forms.TextBox
$text.Multiline = $true
$text.ReadOnly = $true
$text.ScrollBars = 'None'
$text.BorderStyle = 'None'
$text.WordWrap = $true
$text.BackColor = $form.BackColor
$text.Font = $form.Font
$text.Dock = 'Fill'
$text.Text = @'
%TEXT%
'@
$text.SelectionStart = 0
$text.SelectionLength = 0
$form.Controls.Add($text)
$form.Controls.Add($link)
$screen = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$flags = [System.Windows.Forms.TextFormatFlags]::WordBreak
$sz = [System.Windows.Forms.TextRenderer]::MeasureText(
    $text.Text, $text.Font,
    (New-Object System.Drawing.Size(600, 20000)), $flags
)
$h = [int][Math]::Ceiling($sz.Height) + 56
$maxH = [int]($screen.Height - 80)
if ($h -gt $maxH) { $h = $maxH; $text.ScrollBars = 'Vertical' }
$form.ClientSize = New-Object System.Drawing.Size(620, $h)
$form.Add_Shown({ $form.ActiveControl = $link })
$form.ShowDialog() | Out-Null
"""


def autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
    except OSError as e:
        _log.warning("Автозапуск: %s", e)


def start_tray(kara, loop) -> None:
    import pystray
    from PIL import Image

    icon_path = paths.PROJECT_ROOT / "assets" / "icon" / "tray_icon.png"

    def send(cmd: str) -> None:
        asyncio.run_coroutine_threadsafe(
            kara.bridge.send({"type": "command", "command": cmd}), loop
        )

    def request_quit() -> None:
        """Просит цикл событий завершиться штатно (микрофон, история, мост)."""
        events = getattr(kara, "_events", None)
        if events is None:
            _log.warning("Очередь событий недоступна — штатный выход невозможен")
            return
        loop.call_soon_threadsafe(events.put_nowait, "quit")

    def do_exit(icon, item) -> None:
        request_quit()
        icon.stop()

    def do_clear_history(icon, item) -> None:
        """Чистит историю диалога в потоке цикла — без гонок с текущим ходом."""

        async def clear() -> None:
            try:
                await asyncio.to_thread(kara.llm.clear_history)
            except Exception as e:
                _log.warning("Не удалось очистить историю: %s", e)
                return
            await kara.bridge.send(
                {"type": "chat_note", "text": "История диалога очищена."}
            )

        asyncio.run_coroutine_threadsafe(clear(), loop)

    def do_show_memory(icon, item) -> None:
        """Показывает, что Кара помнит: список уходит в окно диалога."""

        async def show() -> None:
            try:
                from . import memory as memory_mod

                facts = memory_mod.facts()
            except Exception as e:  # noqa: BLE001 — память не должна ронять трей
                _log.warning("Память недоступна: %s", e.__class__.__name__)
                facts = []
            if not facts:
                text = "Пока ничего важного не запоминала."
            else:
                text = "\n".join("- %s" % fact for fact in facts)
            await kara.bridge.send(
                {
                    "type": "chat_show",
                    "title": "Что Кара помнит",
                    "text": text,
                    "links": [],
                }
            )

        asyncio.run_coroutine_threadsafe(show(), loop)

    def do_clear_memory(icon, item) -> None:
        """Чистит долгосрочную память (файл memory.md)."""

        async def clear() -> None:
            try:
                from . import memory as memory_mod

                await asyncio.to_thread(memory_mod.clear)
            except Exception as e:  # noqa: BLE001
                _log.warning("Не удалось очистить память: %s", e.__class__.__name__)
                return
            await kara.bridge.send(
                {"type": "chat_note", "text": "Долгосрочная память очищена."}
            )

        asyncio.run_coroutine_threadsafe(clear(), loop)

    def do_show_problems(icon, item) -> None:
        """Показывает журнал отказов инструментов (problems.md)."""

        async def show() -> None:
            try:
                from . import paths as paths_mod

                path = paths_mod.resolve("problems.md")
                text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
            except Exception as e:  # noqa: BLE001
                _log.warning("Журнал проблем недоступен: %s", e.__class__.__name__)
                text = ""
            body = text.strip() or "Пока отказов не было."
            await kara.bridge.send(
                {"type": "chat_show", "title": "Журнал проблем Кары", "text": body, "links": []}
            )

        asyncio.run_coroutine_threadsafe(show(), loop)

    def do_emergency_stop(icon, item) -> None:
        """Аварийный стоп: глушит выполнение инструментов немедленно."""
        asyncio.run_coroutine_threadsafe(kara.do_emergency_stop(), loop)

    def set_access_mode(mode: str):
        """Переключение доступа — ТОЛЬКО отсюда (или из настроек), не моделью."""

        def handler(icon, item) -> None:
            from .tools.registry import MODE_TITLES

            kara.settings["access_mode"] = mode
            try:
                from .config import save_settings

                save_settings(kara.settings)
            except Exception as e:  # noqa: BLE001
                _log.warning("Не удалось сохранить режим доступа: %s", e.__class__.__name__)
            title = MODE_TITLES.get(mode, mode)
            _log.info("Режим доступа Кары: %s", title)

            async def tell() -> None:
                await kara.bridge.send(
                    {"type": "chat_note", "text": "Доступ изменён: %s." % title}
                )

            asyncio.run_coroutine_threadsafe(tell(), loop)

        return handler

    def do_toggle_outside(icon, item) -> None:
        """Разрешение выходить за рабочую папку — переключает только пользователь."""

        value = not bool(kara.settings.get("allow_outside_paths"))
        kara.settings["allow_outside_paths"] = value
        try:
            from .config import save_settings

            save_settings(kara.settings)
        except Exception as e:  # noqa: BLE001
            _log.warning("Не удалось сохранить разрешение: %s", e.__class__.__name__)
        dispatcher = getattr(kara, "_dispatcher", None)
        if dispatcher is not None:
            dispatcher.ctx.allow_outside = value
        _log.info("Выход за рабочую папку: %s", "разрешён" if value else "запрещён")

        async def tell() -> None:
            await kara.bridge.send(
                {
                    "type": "chat_note",
                    "text": "Выход за рабочую папку %s."
                    % ("разрешён (подтверждение всё равно спрошу)" if value else "запрещён"),
                }
            )

        asyncio.run_coroutine_threadsafe(tell(), loop)

    def do_show_journal(icon, item) -> None:
        kara.show_journal()

    # --- голос: кто обращается -------------------------------------------

    def note(text: str) -> None:
        """Короткая заметка в окно диалога (как у остальных пунктов трея)."""

        async def sender() -> None:
            await kara.bridge.send({"type": "chat_note", "text": text})

        asyncio.run_coroutine_threadsafe(sender(), loop)

    def voice_module():
        """Модуль распознавания голоса или None: без него пункты не падают."""
        try:
            from . import voice_id

            return voice_id
        except Exception as e:  # noqa: BLE001 — голос необязателен для трея
            _log.warning("Модуль голоса недоступен: %s", e.__class__.__name__)
            return None

    def voice_instance():
        """Тот же объект VoiceId, что у ядра: движок не должен грузиться дважды."""
        getter = getattr(kara, "voice_id_instance", None)
        if callable(getter):
            try:
                return getter()
            except Exception as e:  # noqa: BLE001
                _log.warning("Объект голоса недоступен: %s", e.__class__.__name__)
                return None
        module = voice_module()
        try:
            return module.VoiceId() if module is not None else None
        except Exception as e:  # noqa: BLE001
            _log.warning("Объект голоса не создался: %s", e.__class__.__name__)
            return None

    def save_voice_setting(field: str, value) -> None:
        kara.settings[field] = value
        try:
            from .config import save_settings

            save_settings(kara.settings)
        except Exception as e:  # noqa: BLE001
            _log.warning("Настройка голоса не сохранилась: %s", e.__class__.__name__)
        apply = getattr(kara, "apply_voice_settings", None)
        if callable(apply):
            apply()

    def do_toggle_voice(icon, item) -> None:
        """Узнавать хозяина по голосу (галочка)."""
        value = not bool(kara.settings.get("voice_id_enabled", True))
        save_voice_setting("voice_id_enabled", value)
        _log.info("Узнавать хозяина по голосу: %s", "включено" if value else "выключено")
        note("Узнавать хозяина по голосу: %s." % ("включено" if value else "выключено"))

    def do_toggle_ignore(icon, item) -> None:
        """Реагировать только на хозяина (галочка)."""
        value = not bool(kara.settings.get("ignore_other_voices", False))
        save_voice_setting("ignore_other_voices", value)
        _log.info("Реагировать только на хозяина: %s", value)
        note(
            "Реагировать только на хозяина: %s."
            % ("включено" if value else "выключено")
        )

    def do_show_voices(icon, item) -> None:
        """Кто записан и где лежат файлы профилей."""
        from . import paths

        lines = []
        module = voice_module()
        instance = voice_instance() if module is not None else None
        if module is None or instance is None:
            lines.append("Распознавание голоса недоступно.")
        else:
            try:
                items = instance.profiles()
            except Exception as e:  # noqa: BLE001
                _log.warning("Профили голоса не читаются: %s", e.__class__.__name__)
                items = []
            if items:
                for record in items:
                    lines.append(
                        "- %s: %d записей, создан %s"
                        % (record["name"], record["samples"], record["created"][:16])
                    )
            else:
                lines.append("Голоса ещё не записаны.")
            try:
                low, high = instance.thresholds()
                lines.append("")
                lines.append("Пороги: свой от %.2f, чужой ниже %.2f." % (high, low))
            except Exception:  # noqa: BLE001 — без порогов список всё равно полезен
                pass
        lines.append(
            "Узнавать хозяина: %s, реагировать только на хозяина: %s."
            % (
                "включено" if bool(kara.settings.get("voice_id_enabled", True)) else "выключено",
                "включено" if bool(kara.settings.get("ignore_other_voices", False)) else "выключено",
            )
        )
        lines.append("")
        lines.append("Файлы профилей: %s" % (paths.DATA_DIR / "voice"))
        text = "\n".join(lines)

        async def show() -> None:
            await kara.bridge.send(
                {
                    "type": "chat_show",
                    "title": "Голосовые профили",
                    "text": text,
                    "links": [],
                }
            )

        asyncio.run_coroutine_threadsafe(show(), loop)

    def do_forget_voices(icon, item) -> None:
        """Забыть профили — только после подтверждения пользователя."""

        def worker() -> None:
            instance = voice_instance()
            if instance is None:
                _message_box("Кара — голос", "Распознавание голоса недоступно.")
                return
            try:
                names = [record["name"] for record in instance.profiles()]
            except Exception as e:  # noqa: BLE001
                _log.warning("Профили голоса не читаются: %s", e.__class__.__name__)
                names = []
            if not names:
                note("Записанных голосов нет — забывать нечего.")
                return
            if not _ask_yes_no(
                "Кара — голос",
                "Забыть голосовые профили: %s?\n\nФайлы профилей будут удалены, "
                "записать голос заново можно в любой момент." % ", ".join(names),
            ):
                return
            results = []
            for name in names:
                try:
                    results.append(str(instance.forget(name)))
                except Exception as e:  # noqa: BLE001
                    _log.warning("Профиль не удалился: %s", e.__class__.__name__)
            _log.info("Голосовые профили удалены: %d", len(results))
            note(" ".join(results) or "Профили голоса удалены.")

        threading.Thread(target=worker, daemon=True).start()

    # --- фоновые задачи и плагины (этап 2) --------------------------------

    def do_show_tasks(icon, item) -> None:
        """Что Кара делает в фоне: список задач и счётчики."""
        text = ""
        getter = getattr(kara, "background_stats_text", None)
        if callable(getter):
            try:
                text = str(getter() or "")
            except Exception as e:  # noqa: BLE001 — пункт трея не должен падать
                _log.warning("Состояние задач не собралось: %s", e.__class__.__name__)
        if not text:
            text = "Фоновых задач нет."

        async def show() -> None:
            await kara.bridge.send(
                {"type": "chat_show", "title": "Фоновые задачи", "text": text, "links": []}
            )

        asyncio.run_coroutine_threadsafe(show(), loop)

    def do_show_subagents(icon, item) -> None:
        """Короткие агенты для длинных задач: кто работал и чем закончил."""
        text = ""
        getter = getattr(kara, "subagent_stats_text", None)
        if callable(getter):
            try:
                text = str(getter() or "")
            except Exception as e:  # noqa: BLE001 — пункт трея не должен падать
                _log.warning("Состояние субагентов не собралось: %s", e.__class__.__name__)
        if not text:
            text = "Субагентов не запускала."

        async def show() -> None:
            await kara.bridge.send(
                {"type": "chat_show", "title": "Субагенты", "text": text, "links": []}
            )

        asyncio.run_coroutine_threadsafe(show(), loop)

    def do_open_plugins(icon, item) -> None:
        """Открывает папку плагинов: туда владелец кладёт свои инструменты.

        Плагины — это код с правами Кары, поэтому папку показываем явно, а не
        ищем её в недрах каталога данных: владелец должен видеть, что подключает.
        """
        try:
            from .tools import plugins

            path = plugins.plugin_dir()
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))  # noqa: S606 — открываем только свой каталог
            _log.info("Открыта папка плагинов")
        except Exception as e:  # noqa: BLE001 — пункт не должен падать
            _log.warning("Папка плагинов не открылась: %s", e.__class__.__name__)
            note("Папка плагинов не открылась (%s)." % e.__class__.__name__)

    from .tools.registry import MODE_READ, MODE_SANDBOX, MODE_WORKDIR

    menu = pystray.Menu(
        pystray.MenuItem("Показать", lambda icon, item: send("show")),
        pystray.MenuItem("Скрыть", lambda icon, item: send("hide")),
        pystray.MenuItem("Диалог с Карой…", lambda icon, item: send("chat_open")),
        pystray.MenuItem("Стоп!", do_emergency_stop),
        pystray.MenuItem(
            "Доступ Кары",
            pystray.Menu(
                pystray.MenuItem(
                    "Только чтение",
                    set_access_mode(MODE_READ),
                    checked=lambda item: str(kara.settings.get("access_mode")) == MODE_READ,
                ),
                pystray.MenuItem(
                    "Запись в рабочей папке",
                    set_access_mode(MODE_SANDBOX),
                    checked=lambda item: str(kara.settings.get("access_mode")) == MODE_SANDBOX,
                ),
                pystray.MenuItem(
                    "Полный доступ в рабочей папке",
                    set_access_mode(MODE_WORKDIR),
                    checked=lambda item: str(kara.settings.get("access_mode")) == MODE_WORKDIR,
                ),
            ),
        ),
        pystray.MenuItem("Журнал действий…", do_show_journal),
        pystray.MenuItem(
            "Разрешить выход из папки",
            do_toggle_outside,
            checked=lambda item: bool(kara.settings.get("allow_outside_paths")),
        ),
        pystray.MenuItem(
            "Голос: узнавать хозяина",
            do_toggle_voice,
            checked=lambda item: bool(kara.settings.get("voice_id_enabled", True)),
        ),
        pystray.MenuItem(
            "Голос: реагировать только на хозяина",
            do_toggle_ignore,
            checked=lambda item: bool(kara.settings.get("ignore_other_voices", False)),
        ),
        pystray.MenuItem("Голос: кто записан…", do_show_voices),
        pystray.MenuItem("Голос: забыть профиль…", do_forget_voices),
        pystray.MenuItem("Фоновые задачи…", do_show_tasks),
        pystray.MenuItem("Субагенты…", do_show_subagents),
        pystray.MenuItem("Папка плагинов…", do_open_plugins),
        pystray.MenuItem("Очистить историю", do_clear_history),
        pystray.MenuItem("Что Кара помнит…", do_show_memory),
        pystray.MenuItem("Журнал проблем…", do_show_problems),
        pystray.MenuItem("Очистить память", do_clear_memory),
        pystray.MenuItem(
            "Автозапуск",
            lambda icon, item: set_autostart(not autostart_enabled()),
            checked=lambda item: autostart_enabled(),
        ),
        pystray.MenuItem(
            "API-ключ…",
            lambda icon, item: _run_guarded("API-ключ", prompt_and_apply, kara, loop),
        ),
        pystray.MenuItem(
            "Настройка…",
            lambda icon, item: _run_guarded("Настройка", open_settings, kara, loop),
        ),
        pystray.MenuItem(
            "О программе…",
            lambda icon, item: _run_guarded("О программе", show_about, kara.settings),
        ),
        pystray.MenuItem("Выход", do_exit),
    )
    img = Image.open(icon_path).convert("RGBA").resize((64, 64), Image.LANCZOS)
    img.load()
    icon = pystray.Icon("Kara", img, "Кара — голосовой ассистент", menu)

    def setup(icon_) -> None:
        icon_.visible = True

    threading.Thread(target=lambda: icon.run(setup=setup), daemon=True).start()
