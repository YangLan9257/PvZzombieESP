# -*- coding: utf-8 -*-
"""
Plants vs. Zombies 1.2.0.1096 (Steam GOTY) 透視 / ESP 浮窗工具

在遊戲視窗上方疊加一個透明置頂浮窗，即時用方框標出記憶體中存活且具行動能力的殭屍
（包含尚未進入畫面右側的殭屍，於右緣以箭頭與距離提示），
並顯示殭屍類型 / 所在列 / 血量。

用法:
    python pvz_wallhack.py            # 啟動透視浮窗 (先開遊戲並進入關卡)
    python pvz_wallhack.py --info     # 只列印一次記憶體狀態與殭屍清單
    python pvz_wallhack.py --watch    # 監看殭屍血量/死亡旗標變化 (不畫窗)
"""
import ctypes
import struct
import sys
import time

try:
    import pymem
    import win32gui
except ImportError:
    print("缺少依賴，請先執行: pip install pymem pywin32")
    raise SystemExit(1)

# ---- 1.2.0.1096 offset table (absolute VA, ImageBase 0x400000) ----
LWN_ADDR = 0x731C50        # LawnApp* 全域指標位址
OFF_BOARD = 0x868          # LawnApp -> Board* (關卡棋盤物件)
OFF_GAME_UI = 0x91C        # LawnApp -> game_ui (1 選單, 2 選卡, 3 戰鬥中)
OFF_GAME_MODE = 0x918
OFF_FRAME_DURATION = 0x4B4

OFF_ZOMBIE_ARRAY = 0xA8    # Board -> Zombie[] 陣列起始指標
OFF_ZOMBIE_MAX = 0xAC      # Board -> 殭屍陣列容量上限
OFF_PLANT_ARRAY = 0xC4
OFF_PLANT_MAX = 0xC8
OFF_SCENE = 0x5564
OFF_LEVEL = 0x5568
OFF_SUN = 0x5578

ZOMBIE_STRIDE = 0x168      # 單一 Zombie 結構體步長 (bytes)
Z_ROW = 0x1C               # 所在列 (0..5)
Z_TYPE = 0x24              # 殭屍類型索引
Z_PHASE = 0x28             # 行為狀態/階段
Z_X = 0x2C                 # 邏輯座標 X (float)
Z_Y = 0x30                 # 邏輯座標 Y (float)
Z_BA = 0xBA                # 狀態旗標位元組 (實測倒地/退場時會歸零)
Z_BODY_HP = 0xCC           # 本體血量 (int)
Z_HELM_HP = 0xD4           # 防具/帽子血量 (int)
Z_DEAD = 0xEC              # 死亡/槽位回收旗標 (byte)

# 行動能力/死亡過濾開關
HIDE_ON_BODY_HP_LE_ZERO = True   # 本體血量 <= 0 立即隱藏 (不等帽子/屍體消失)
FILTER_BY_PHASE = False          # 若實測確認某 phase 代表倒地/灰燼，可改 True
DEAD_PHASES = set()              # 可填入倒地/死亡階段整數，例如 {3, 4}
HIDE_ON_BA_ZERO = True           # 0xBA 歸零即視為失去行動能力/進入退場
HIDE_BA_ONLY_ON_FIELD = True     # 僅對已進場 (x < 900) 目標套用 0xBA 歸零隱藏，避免剛生成閃爍
DEBUG_DYING_BYTES = True         # --watch 時在 dead==1 或 hp 變動時列印 A0..F7

CLIENT_W, CLIENT_H = 800, 600
LAWN_TOP = 80
ROW_HEIGHT = 85
ZOMBIE_ROW_Y0 = 50
ZOMBIE_ROW_DY = 100

ZOMBIE_NAMES = [
    "普僵", "旗幟", "路障", "撐杆", "鐵桶", "讀報", "鐵門", "橄欖",
    "舞王", "伴舞", "鴨子", "潛水", "冰車", "雪橇", "海豚", "小丑",
    "氣球", "礦工", "跳跳", "雪人", "蹦極", "扶梯", "投籃", "白眼",
    "小鬼", "僵王", "豌豆", "堅果", "辣椒", "機槍", "倭瓜", "高牆", "紅眼",
]

BOX_SIZE = {25: (190, 150), 24: (42, 60), 16: (46, 110), 12: (110, 90), 13: (120, 90)}
DEFAULT_BOX = (62, 100)
BOX_OFFSET_X = 20          # 方框向右微調偏移 (邏輯座標)
BOX_COLOR = "#ff3b30"      # 方框紅色
TEXT_COLOR = "#00e676"     # 字體綠色
TEXT_OUTLINE = "#141414"   # 描邊底色 (不可用 #010101 以免被色鍵去背)


def enable_dpi_awareness():
    """啟用 DPI 感知，避免 Windows 縮放導致浮窗與遊戲客戶區錯位。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class PvZ:
    """封裝對 popcapgame1.exe 的唯讀記憶體讀取與殭屍結構解析。"""

    def __init__(self):
        self.pm = None
        self.proc_name = None

    def attach(self):
        """依序嘗試附加到遊戲進程，並驗證 LawnApp 全域指標是否可讀。"""
        for name in ("popcapgame1.exe", "PlantsVsZombies.exe"):
            try:
                self.pm = pymem.Pymem(name)
                self.proc_name = name
                if self.read_u32(LWN_ADDR):
                    return True
                self.pm = None
            except Exception:
                self.pm = None
        return False

    @property
    def pid(self):
        return self.pm.process_id if self.pm else None

    def _read(self, addr, size):
        try:
            return self.pm.read_bytes(addr, size)
        except Exception:
            return None

    def read_u32(self, addr):
        b = self._read(addr, 4)
        return struct.unpack("<I", b)[0] if b else 0

    def read_i32(self, addr):
        b = self._read(addr, 4)
        return struct.unpack("<i", b)[0] if b else 0

    def state(self):
        """讀取 LawnApp -> Board 層級狀態與殭屍陣列指標/容量。"""
        lawn = self.read_u32(LWN_ADDR)
        if not lawn:
            return None
        board = self.read_u32(lawn + OFF_BOARD)
        st = {
            "lawn": lawn,
            "board": board,
            "game_ui": self.read_i32(lawn + OFF_GAME_UI),
            "game_mode": self.read_i32(lawn + OFF_GAME_MODE),
        }
        if board:
            st["scene"] = self.read_i32(board + OFF_SCENE)
            st["level"] = self.read_i32(board + OFF_LEVEL)
            st["sun"] = self.read_i32(board + OFF_SUN)
            st["zombie_max"] = self.read_i32(board + OFF_ZOMBIE_MAX)
            st["zombie_ptr"] = self.read_u32(board + OFF_ZOMBIE_ARRAY)
        return st

    def zombies(self, include_dying=False):
        """批次讀取殭屍陣列並套用死亡/失去行動能力過濾，按列與 X 座標排序。"""
        st = self.state()
        if not st or not st.get("board"):
            return []
        zptr = st.get("zombie_ptr") or 0
        zmax = st.get("zombie_max") or 0
        if not zptr or zmax <= 0 or zmax > 1000:
            return []
        # 單次整塊讀取整張殭屍陣列，降低跨進程 ReadProcessMemory 次數
        data = self._read(zptr, zmax * ZOMBIE_STRIDE)
        if not data:
            return []
        out = []
        for i in range(zmax):
            base = i * ZOMBIE_STRIDE
            if len(data) < base + ZOMBIE_STRIDE:
                break
            dead = data[base + Z_DEAD]
            b_ba = data[base + Z_BA]
            row = struct.unpack_from("<i", data, base + Z_ROW)[0]
            ztype = struct.unpack_from("<i", data, base + Z_TYPE)[0]
            phase = struct.unpack_from("<i", data, base + Z_PHASE)[0]
            x, y = struct.unpack_from("<ff", data, base + Z_X)
            hp, helm = struct.unpack_from("<ii", data, base + Z_BODY_HP)
            # 基礎合法性檢查，排除未初始化或殘留槽位
            if ztype < 0 or ztype >= len(ZOMBIE_NAMES) or row < 0 or row > 5:
                continue
            if x < -300 or x > 1100 or y < 20 or y > 640 or phase < 0 or phase > 80:
                continue

            # 綜合判定：槽位回收、本體血量歸零、指定 phase，或場內 0xBA 歸零
            ba_zero = b_ba == 0 and (not HIDE_BA_ONLY_ON_FIELD or x < 900)
            is_dying = (
                bool(dead)
                or (HIDE_ON_BODY_HP_LE_ZERO and hp <= 0)
                or (FILTER_BY_PHASE and phase in DEAD_PHASES)
                or (HIDE_ON_BA_ZERO and ba_zero)
            )
            if is_dying and not include_dying:
                continue

            tail_hex = data[base + 0xA0:base + 0xF8].hex(" ")
            out.append({
                "index": i, "row": row, "type": ztype,
                "name": ZOMBIE_NAMES[ztype], "phase": phase,
                "x": x, "y": y, "hp": hp, "helm": helm,
                "dead": dead, "ba": b_ba, "dying": is_dying, "tail_hex": tail_hex,
            })
        out.sort(key=lambda z: (z["row"], -z["x"]))
        return out


def find_game_hwnd(pid):
    """透過 PID 枚舉頂層視窗，取得遊戲主視窗 HWND。"""
    found = []
    import win32process

    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
            _, wpid = win32process.GetWindowThreadProcessId(hwnd)
            if wpid == pid:
                found.append(hwnd)
        return True

    win32gui.EnumWindows(cb, None)
    return found[0] if found else None


def run_overlay(pvz):
    """建立透明置頂 tkinter 浮窗，並以 ~30ms 週期跟隨遊戲視窗重繪 ESP。"""
    import tkinter as tk

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    transparent = "#010101"
    root.configure(bg=transparent)
    root.attributes("-transparentcolor", transparent)
    canvas = tk.Canvas(root, bg=transparent, highlightthickness=0, bd=0)
    canvas.pack(fill="both", expand=True)

    def draw_outlined_text(x, y, text, fill, font, anchor="sw"):
        # 四向偏移描邊提升淺色字體在亮底草皮上的可讀性
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            canvas.create_text(
                x + dx, y + dy, text=text, anchor=anchor, fill=TEXT_OUTLINE, font=font
            )
        canvas.create_text(x, y, text=text, anchor=anchor, fill=fill, font=font)

    print("透視浮窗已啟動: 請保持遊戲視窗可見 (按 Ctrl+C 或關閉主控台結束)")

    def tick():
        try:
            hwnd = find_game_hwnd(pvz.pid) if pvz.pm else None
            if not hwnd:
                root.withdraw()
                root.after(300, tick)
                return
            # 同步客戶區螢幕座標與縮放比例，避免邊框與標題列干擾對齊
            l, t = win32gui.ClientToScreen(hwnd, (0, 0))
            _, _, cw, ch = win32gui.GetClientRect(hwnd)
            root.geometry("%dx%d+%d+%d" % (cw, ch, l, t))
            root.deiconify()
            canvas.delete("all")
            sx, sy = cw / CLIENT_W, ch / CLIENT_H
            font_sz = max(9, int(round(9 * min(sx, sy))))
            font_cfg = ("Microsoft YaHei", font_sz, "bold")

            for z in pvz.zombies():
                w, h = BOX_SIZE.get(z["type"], DEFAULT_BOX)
                x, y = z["x"] + BOX_OFFSET_X, z["y"]
                label = "%s R%d HP:%d" % (z["name"], z["row"] + 1, z["hp"])
                if x > CLIENT_W:
                    # 尚未進場的殭屍改在畫面右緣畫箭頭與距離提示
                    ay = int(min(max(y, 20), CLIENT_H - 20) * sy)
                    ax = cw - 8
                    canvas.create_polygon(
                        ax, ay, ax - 16, ay - 11, ax - 16, ay + 11,
                        fill=BOX_COLOR, outline="#ffffff"
                    )
                    draw_outlined_text(
                        ax - 22, ay, "距 %.0f" % (x - CLIENT_W),
                        TEXT_COLOR, font_cfg, anchor="e"
                    )
                else:
                    x0, y0 = int(x * sx), int(y * sy)
                    x1, y1 = int((x + w) * sx), int((y + h) * sy)
                    canvas.create_rectangle(x0, y0, x1, y1, outline=BOX_COLOR, width=2)
                    draw_outlined_text(
                        x0, max(0, y0 - 2), label, TEXT_COLOR, font_cfg, anchor="sw"
                    )
            root.after(30, tick)
        except Exception as e:
            print("tick error:", e)
            root.after(500, tick)

    root.after(10, tick)
    root.mainloop()


def main():
    """程式進入點：初始化 DPI、附加進程，並依命令列參數分流至 info / watch / overlay。"""
    enable_dpi_awareness()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    pvz = PvZ()
    if not pvz.attach():
        print("未找到執行中的植物大戰殭屍 (popcapgame1.exe / PlantsVsZombies.exe)。")
        print("請先透過 Steam 啟動遊戲並進入關卡。")
        if getattr(sys, "frozen", False):
            try:
                input("按 Enter 鍵離開...")
            except Exception:
                pass
        return 1

    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "--info":
        print("進程:", pvz.proc_name, "pid:", pvz.pid)
        st = pvz.state()
        print("狀態:", st)
        zs = pvz.zombies(include_dying=True)
        print("記憶體殭屍 (含瀕死):", len(zs))
        for z in zs:
            print(
                "  #%d %s row=%d x=%.1f y=%.1f phase=%d hp=%d helm=%d dead=%d ba=%d dying=%s"
                % (
                    z["index"], z["name"], z["row"], z["x"], z["y"],
                    z["phase"], z["hp"], z["helm"], z["dead"], z["ba"], z["dying"],
                )
            )
        return 0
    if mode == "--watch":
        try:
            prev = {}
            while True:
                zs = pvz.zombies(include_dying=True)
                for z in zs:
                    key = z["index"]
                    cur = (z["hp"], z["helm"], z["dead"], z["ba"], z["dying"], z["phase"])
                    if prev.get(key) != cur:
                        prev[key] = cur
                        print(
                            "%s #%d %s hp=%d helm=%d dead=%d ba=%d dying=%s phase=%d"
                            % (
                                time.strftime("%H:%M:%S"), key, z["name"],
                                z["hp"], z["helm"], z["dead"], z["ba"], z["dying"], z["phase"],
                            )
                        )
                        if DEBUG_DYING_BYTES and (z["dead"] or z["hp"] <= 270):
                            print("   A0..F7:", z["tail_hex"])
                time.sleep(0.1)
        except KeyboardInterrupt:
            return 0
    run_overlay(pvz)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
