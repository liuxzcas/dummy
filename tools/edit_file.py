"""旧 Python 调用兼容入口。模型统一使用 write_file。"""
from .write_file import write_file_handler


def edit_file_handler(path, old_string, new_string, verify=True, _confirm=None):
    return write_file_handler(path, new_string, mode="replace", old_string=old_string,
                              verify=verify, _confirm=_confirm)
