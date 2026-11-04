"""Регрессия визуализации окна (исходники preview.gd).

02.11.2026 Кара пропала с экрана: прямоугольник passthrough считался по локальной
позе кости вместо мировой, точка проекции ушла за пределы окна, прямоугольник
выродился в полоску 32 px — а window_set_mouse_passthrough на Windows уходит в
SetWindowRgn, который обрезает не только ввод, но и отрисовку. В итоге окно
рисовалось на 2.6% площади, то есть Кара была невидима.

Тесты ниже — дешёвая страховка от повторения: они проверяют инварианты исходника,
которые нельзя проверить в Python иначе.
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import paths  # noqa: E402

PREVIEW = paths.PROJECT_ROOT / "preview" / "preview.gd"


def _body(source: str, func: str) -> str:
    """Тело функции GDScript (до следующего 'func' на нулевом отступе)."""
    start = source.index("func %s(" % func)
    rest = source[start:]
    match = re.search(r"\nfunc ", rest)
    return rest[: match.start()] if match else rest


class VisualRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = PREVIEW.read_text(encoding="utf-8")

    def test_region_rect_uses_measured_content(self):
        """Основной источник области — замер отрисованных пикселей кадра.

        Расчёт по габаритам скиннед-меша (bind-поза) давал 2272x4623 px при
        реальных 500x740, из-за чего область падала в «безопасные» 70% окна и
        обрезала Кару по 40 px с боков и 135 px снизу.
        """
        body = _body(self.src, "_silhouette_rect")
        self.assertIn("content_rect", body, "область не использует замер кадра")
        self.assertIn("_measure_content_rect", self.src, "нет замера отрисованной области")
        self.assertIn("get_used_rect", self.src, "замер не считает границы по альфе кадра")

    def test_region_rect_has_safety_fallbacks(self):
        body = _body(self.src, "_silhouette_rect")
        # Любая неопределённость должна давать валидную область, а не мусор.
        # Запасной вариант — ОКНО ЦЕЛИКОМ: обрезать Кару хуже, чем лишний раз
        # перехватить клик в пустом углу.
        self.assertIn("return full", body, "нет запасного прямоугольника на всё окно")
        self.assertNotIn("_safe_rect", body, "вернулся обрезающий «безопасный» прямоугольник")
        self.assertIn("is_finite", body, "нет проверки конечности проекции")
        self.assertIn("is_position_behind", body, "нет проверки точки за камерой")
        self.assertIn("intersection", body, "прямоугольник не ограничивается окном")

    def test_region_remeasured_after_model_load_and_zoom(self):
        self.assertIn("_schedule_content_measure", _body(self.src, "_load_model"),
                      "область не пересчитывается после загрузки модели")
        zoom = _body(self.src, "_unhandled_input")
        self.assertGreaterEqual(zoom.count("_schedule_content_measure"), 2,
                                "зум не пересчитывает замер области")

    def test_visibility_change_forces_repaint(self):
        """Смена формы окна без перерисовки оставляла «хвост причёски».

        При скрытии/показе формы (SetWindowRgn) Windows не перерисовывает окно
        сама, поэтому окно сдвигается на пиксель и обратно.
        """
        self.assertIn("_force_repaint", _body(self.src, "_apply_passthrough"),
                      "смена видимости не просит перерисовать окно")
        self.assertIn("_force_repaint", _body(self.src, "_update_passthrough"),
                      "смена области не просит перерисовать окно")

    def test_hidden_window_uses_region_not_broken_flag(self):
        """Скрытие — форма из трёх точек вне окна.

        Флаг WINDOW_FLAG_MOUSE_PASSTHROUGH проверен на 4.7.2: он не выставляет
        WS_EX_TRANSPARENT ни одному окну процесса, поэтому сквозной ввод делается
        формой (SetWindowRgn).
        """
        body = _body(self.src, "_update_passthrough")
        self.assertIn("Vector2(-100, -100)", body, "нет формы вне окна для скрытого состояния")

    def test_region_rect_never_degenerates_to_thirty_two_pixels(self):
        body = _body(self.src, "_silhouette_rect")
        # Именно эта заглушка превращала окно в полоску 32 px.
        self.assertNotIn("Vector2(32.0, 32.0)", body, "вернулся вырожденный прямоугольник")

    def test_region_uses_world_space_model_bounds(self):
        body = _body(self.src, "_silhouette_rect")
        # Габариты модели должны переводиться в мир: локальная поза кости давала
        # точку за пределами окна.
        self.assertIn("_combined_aabb", body, "габариты модели не используются")
        self.assertIn("global_transform", body, "нет перевода в мировые координаты")

    def test_window_starts_visible(self):
        body = _body(self.src, "_ready")
        self.assertRegex(body, r"win_visible\s*=\s*true", "окно больше не показывается при запуске")

    def test_autohide_waits_for_first_activity(self):
        self.assertIn("wake_seen", self.src, "нет признака первого взаимодействия")
        body = _body(self.src, "_apply_state")
        self.assertIn("wake_seen", body, "idle снова прячет Кару до первого взаимодействия")

    def test_region_recomputed_after_model_load(self):
        body = _body(self.src, "_load_model")
        self.assertIn("passthrough_dirty = true", body, "область не пересчитывается после загрузки модели")

    def test_hint_is_never_clipped(self):
        body = _body(self.src, "_silhouette_rect")
        self.assertIn("hint.visible", body, "подсказка может быть отрезана областью окна")


if __name__ == "__main__":
    unittest.main()
