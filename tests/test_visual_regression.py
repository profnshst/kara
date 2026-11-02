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

    def test_region_rect_has_safety_fallbacks(self):
        body = _body(self.src, "_silhouette_rect")
        # Любая неопределённость должна давать валидную область, а не мусор.
        self.assertIn("_safe_rect", body, "нет запасного прямоугольника")
        self.assertIn("is_finite", body, "нет проверки конечности проекции")
        self.assertIn("is_position_behind", body, "нет проверки точки за камерой")
        self.assertIn("intersection", body, "прямоугольник не ограничивается окном")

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
