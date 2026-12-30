from src.commands.command import Command


class CommandService:
    def __init__(self):
        self.undo_stack: list[Command] = []
        self.redo_stack: list[Command] = []
        # Вызывается после любого изменения сцены через команды
        self.on_change = None

    def _changed(self):
        if self.on_change:
            self.on_change()

    def clear_history(self) -> None:
        self.undo_stack.clear()
        self.redo_stack.clear()

    def append(self, command: Command):
        self.redo_stack.clear()
        self.undo_stack.append(command)
        self._changed()

    def execute(self, command: Command):
        command.execute()
        self.append(command)

    def undo(self):
        if self.undo_stack:
            command = self.undo_stack.pop()
            command.undo()
            self.redo_stack.append(command)
            self._changed()

    def redo(self):
        if self.redo_stack:
            command = self.redo_stack.pop()
            command.execute()
            self.undo_stack.append(command)
            self._changed()
