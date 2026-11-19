# -*- coding: utf-8 -*-
"""图形界面启动器：出错时弹窗并写日志，避免 pythonw 静默退出"""

import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (HERE, os.path.join(HERE, "vendor")):
    if p not in sys.path:
        sys.path.insert(0, p)

LOG = os.path.join(HERE, "启动错误.log")


def fail(tb):
    try:
        with open(LOG, "w", encoding="utf-8") as f:
            f.write(tb)
    except Exception:
        pass
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror("启动失败",
                             tb[-1500:] + "\n\n完整信息已写入：\n" + LOG)
        r.destroy()
    except Exception:
        pass


try:
    import furigana_lyrics as fl
    fl.run_gui()
except Exception:
    fail(traceback.format_exc())
    raise
