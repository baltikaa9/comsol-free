from collections import OrderedDict

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg


class FieldCanvas(FigureCanvasQTAgg):
    """Повторно показывает последние отрисованные поля при прокрутке назад."""

    _budget = 48 * 1024 * 1024

    def __init__(self, figure):
        super().__init__(figure)
        self._frames = OrderedDict()
        self._pending = None
        self.mpl_connect("draw_event", self._remember)
        self.mpl_connect("resize_event", self._reset)

    def _reset(self, event):
        self._frames.clear()
        self._pending = None

    def show_field(self, mode, frame, values):
        # Сравниваем сами данные, чтобы не показать старое поле при замене GRD.
        size = values.nbytes + self.get_renderer().buffer_rgba().nbytes
        capacity = self._budget // size
        if not capacity:
            self.draw_idle()
            return
        key = (mode, frame, values.tobytes())
        if key in self._frames:
            self._frames.move_to_end(key)
            self.restore_region(self._frames[key])
            self.update()
            return
        while len(self._frames) >= capacity:
            self._frames.popitem(last=False)
        self._pending = key
        self.draw_idle()

    def _remember(self, event):
        if self._pending is not None and not self.is_saving():
            self._frames[self._pending] = self.copy_from_bbox(self.figure.bbox)
            self._pending = None

    def cancel_pending(self):
        # Несколько сигналов ползунка могут прийти до одного draw_event.
        self._pending = None
