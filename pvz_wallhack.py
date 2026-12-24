# -*- coding: utf-8 -*-
"""
Plants vs. Zombies 1.2.0.1096 (Steam GOTY) 透视 + 多功能修改器

在游戏窗口上方叠加一个透明置顶浮窗:
  - 僵尸透视: 方框标出内存里所有存活僵尸 (包括还没走进屏幕右侧的僵尸,
    在屏幕右缘用箭头和距离标出), 显示类型 / 所在行 / 血量 + 防具。
  - 植物透视: 标出所有存活植物, 显示名称 / 血量, 被啃时变色警告。
  - 左上角 HUD: 阳光 / 关卡 / 僵尸数 / 植物数。

用法:
    python pvz_wallhack.py            # 启动透视浮窗 (非管理员会自动请求管理员权限)
    python pvz_wallhack.py --info     # 只打印一次内存里的状态、僵尸和植物列表
    python pvz_wallhack.py --watch    # 每秒在控制台打印状态 (不画窗)
    python pvz_wallhack.py --no-elevate   # 不自动提权 (调试用)

浮窗快捷键 (全局生效, 不需要游戏窗口有焦点):
    F1  僵尸透视开关          F2  植物透视开关
    F3  僵尸残血 (一击必杀)   F4  阳光设为 9999
    F5  植物回满血            F6  植物无敌 (9999 血)
    F12 关闭浮窗

说明:
    Steam 版 PlantsVsZombies.exe 是个 DRM 外壳, 真正的游戏逻辑跑在
    popcapgame1.exe / popcapgame2.exe 里, 脚本会自动查找 popcapgame* 进程。
"""
import ctypes
import os
import struct
import subprocess
import sys
import time

try:
    import pymem
    import win32gui
except ImportError:
    print("缺少依赖, 请先执行: pip install pymem pywin32")
    raise SystemExit(1)

# ---- 1.2.0.1096 offset table (absolute VA, ImageBase 0x400000) ----
LWN_ADDR = 0x731C50        # LawnApp* 全局指针
OFF_BOARD = 0x868          # LawnApp -> Board*
OFF_GAME_UI = 0x91C        # LawnApp -> game_ui (1 菜单, 2 选卡, 3 战斗中)
OFF_GAME_MODE = 0x918
OFF_FRAME_DURATION = 0x4B4

OFF_ZOMBIE_ARRAY = 0xA8    # Board -> Zombie[] 数组起始指针
OFF_ZOMBIE_MAX = 0xAC      # Board -> 僵尸数组容量上限
OFF_PLANT_ARRAY = 0xC4     # Board -> Plant[] 数组起始指针
OFF_PLANT_MAX = 0xC8       # Board -> 植物数组容量上限
OFF_SCENE = 0x5564
OFF_LEVEL = 0x5568
OFF_SUN = 0x5578

ZOMBIE_STRIDE = 0x168      # 单个 Zombie 结构步长 (实测)
Z_ROW = 0x1C               # 所在行 (0..5)
Z_TYPE = 0x24              # 僵尸类型索引
Z_PHASE = 0x28             # 行为状态/阶段
Z_X = 0x2C                 # 逻辑坐标 X (float)
Z_Y = 0x30                 # 逻辑坐标 Y (float)
Z_BA = 0xBA                # 状态旗标 (实测倒地/退场时归零)
Z_BODY_HP = 0xC8           # 本体当前血量 (int, 随受击实时减少)
Z_BODY_MAX = 0xCC          # 本体最大血量 (int, 普僵 270 / 撑杆 500)
Z_HELM_HP = 0xD0           # 防具/帽子当前血量 (int, 路障/铁桶)
Z_HELM_MAX = 0xD4          # 防具最大血量 (int, 路障 370)
Z_SHIELD_HP = 0xD8         # 护盾/门当前血量 (int, 铁门/扶梯)
Z_SHIELD_MAX = 0xDC        # 护盾最大血量 (int)
Z_DEAD = 0xEC              # 槽位未使用/僵尸已移除旗标 (byte)

PLANT_STRIDE = 0x14C       # 单个 Plant 结构步长 (实测)
P_X = 0x8                  # 逻辑坐标 X (int)
P_Y = 0xC                  # 逻辑坐标 Y (int)
P_ROW = 0x1C               # 所在行 (0..5)
P_TYPE = 0x24              # 植物类型索引
P_COL = 0x28               # 所在列 (0..8)
P_HP = 0x40                # 当前血量 (int)
P_MAX_HP = 0x44            # 最大血量 (int)

# 失效/濒死僵尸过滤开关
HIDE_ON_BODY_HP_LE_ZERO = True   # 本体血量 <= 0 立即隐藏
FILTER_BY_PHASE = False          # 若实测确认某 phase 代表倒地/灰烬, 可改 True
DEAD_PHASES = set()              # 可填入死亡阶段整数, 例如 {3, 4}
HIDE_ON_BA_ZERO = True           # 0xBA 归零即视为失去行动能力/进入退场
HIDE_BA_ONLY_ON_FIELD = True     # 仅对已进场 (x < 900) 目标套用

SUN_TARGET = 9999
PLANT_INVINCIBLE_HP = 9999

CLIENT_W, CLIENT_H = 800, 600
LAWN_TOP = 80
ROW_HEIGHT = 85
# 实测: 第 0 行僵尸 y=50, 之后每行 +100 (50/150/250/350/450)
ZOMBIE_ROW_Y0 = 50
ZOMBIE_ROW_DY = 100

ZOMBIE_NAMES = [
    "普僵", "旗帜", "路障", "撑杆", "铁桶", "读报", "铁门", "橄榄",
    "舞王", "伴舞", "鸭子", "潜水", "冰车", "雪橇", "海豚", "小丑",
    "气球", "矿工", "跳跳", "雪人", "蹦极", "扶梯", "投篮", "白眼",
    "小鬼", "僵王", "豌豆", "坚果", "辣椒", "机枪", "倭瓜", "高墙", "红眼",
]

PLANT_NAMES = [
    "豌豆", "向日葵", "樱桃炸弹", "坚果墙", "土豆雷", "寒冰射手", "大嘴花",
    "双发射手", "小喷菇", "阳光菇", "大喷菇", "墓碑吞噬者", "魅惑菇", "胆小菇",
    "寒冰菇", "毁灭菇", "睡莲", "窝瓜", "三线射手", "缠绕水草", "火爆辣椒",
    "地刺", "火炬树桩", "高坚果", "海蘑菇", "路灯花", "仙人掌", "三叶草",
    "裂荚射手", "杨桃", "南瓜头", "磁力菇", "卷心菜投手", "花盆", "玉米投手",
    "咖啡豆", "大蒜", "叶子保护伞", "金盏花", "西瓜投手", "机枪射手",
    "双子向日葵", "忧郁菇", "香蒲", "冰西瓜", "吸金磁", "地刺王",
    "玉米加农炮", "模仿者",
]

# 每种僵尸的估计包围盒 (宽, 高), 其余用默认值
BOX_SIZE = {25: (190, 150), 24: (42, 60), 16: (46, 110), 12: (110, 90), 13: (120, 90)}
DEFAULT_BOX = (62, 100)
BOX_OFFSET_X = 20          # 方框向右微调偏移 (逻辑坐标)
THREAT_TYPES = (23, 32, 25)  # 白眼 / 红眼 / 僵王

COLOR_SPECIAL = "#ff3b30"
COLOR_ARMOR = "#ff9500"
COLOR_NORMAL = "#00e676"
COLOR_PLANT = "#00d4ff"
COLOR_PLANT_HURT = "#ffd60a"
TEXT_OUTLINE = "#141414"

VK_F1, VK_F2, VK_F3, VK_F4, VK_F5, VK_F6, VK_F12 = 0x70, 0x71, 0x72, 0x73, 0x74, 0x75, 0x7B


def enable_dpi_awareness():
    """启用 DPI 感知, 避免 Windows 缩放导致浮窗与游戏客户区错位。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _shell_execute_runas(exe, params, cwd):
    """调用 ShellExecuteW 以管理员身份启动 (单独封装, 便于测试)。"""
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, cwd, 1)


def ensure_admin(argv):
    """不是管理员时通过 UAC 重新以管理员身份启动自己, 原进程随后退出。"""
    low = [a.lower() for a in argv]
    if is_admin() or "--no-elevate" in low or "--elevated" in low:
        return
    frozen = getattr(sys, "frozen", False)
    extra = ["--elevated"]
    if any(a in ("--info", "--watch") for a in argv):
        extra.append("--pause")
    if frozen:
        exe = sys.executable
        args = [a for a in argv[1:] if a != "--no-elevate"] + extra
    else:
        exe = sys.executable
        args = [os.path.abspath(sys.argv[0])] + [a for a in argv[1:] if a != "--no-elevate"] + extra
    params = subprocess.list2cmdline(args)
    try:
        rc = _shell_execute_runas(exe, params, os.getcwd())
    except Exception as e:
        print("提权启动失败:", e)
        return
    if rc > 32:
        raise SystemExit(0)
    print("需要管理员权限, 但提权启动失败 (可能取消了 UAC 弹窗), 继续以当前权限运行。")


def _process_candidates():
    """优先列出当前正在运行的 popcapgame*.exe, 再补上常见进程名。"""
    names = []
    try:
        for pe in pymem.process.list_processes():
            n = pe.szExeFile
            if isinstance(n, bytes):
                n = n.decode("mbcs", errors="ignore")
            n = str(n)
            low = n.lower()
            if low.startswith("popcapgame") and low not in [x.lower() for x in names]:
                names.append(n)
    except Exception:
        pass
    for n in ("popcapgame1.exe", "popcapgame2.exe", "popcapgame3.exe", "PlantsVsZombies.exe"):
        if n.lower() not in [x.lower() for x in names]:
            names.append(n)
    return names


class PvZ:
    """封装对 popcapgame*.exe 的内存读写和结构解析。"""

    def __init__(self):
        self.pm = None
        self.proc_name = None

    def attach(self):
        """查找游戏进程并附加, 验证 LawnApp 全局指针是否可读。"""
        self.pm = None
        self.proc_name = None
        for name in _process_candidates():
            try:
                pm = pymem.Pymem(name)
                self.pm = pm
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
        if not self.pm:
            return None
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

    def _write_i32(self, addr, value):
        if not self.pm:
            return False
        try:
            self.pm.write_bytes(addr, struct.pack("<i", value), 4)
            return True
        except Exception:
            return False

    def state(self):
        """读一次游戏状态; 未进入关卡时 board 为 0。"""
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
            st["plant_max"] = self.read_i32(board + OFF_PLANT_MAX)
            st["plant_ptr"] = self.read_u32(board + OFF_PLANT_ARRAY)
        return st

    def zombies(self, include_dying=False):
        """返回所有存活僵尸 dict 列表, 按行和 X 坐标排序。"""
        st = self.state()
        if not st or not st.get("board"):
            return []
        zptr = st.get("zombie_ptr") or 0
        zmax = st.get("zombie_max") or 0
        if not zptr or zmax <= 0 or zmax > 1000:
            return []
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
            hp = struct.unpack_from("<i", data, base + Z_BODY_HP)[0]
            hp_max = struct.unpack_from("<i", data, base + Z_BODY_MAX)[0]
            helm = struct.unpack_from("<i", data, base + Z_HELM_HP)[0]
            shield = struct.unpack_from("<i", data, base + Z_SHIELD_HP)[0]
            if ztype < 0 or ztype >= len(ZOMBIE_NAMES) or row < 0 or row > 5:
                continue
            if x < -300 or x > 1100 or y < 20 or y > 640 or phase < 0 or phase > 80:
                continue
            ba_zero = b_ba == 0 and (not HIDE_BA_ONLY_ON_FIELD or x < 900)
            is_dying = (
                bool(dead)
                or (HIDE_ON_BODY_HP_LE_ZERO and hp <= 0)
                or (FILTER_BY_PHASE and phase in DEAD_PHASES)
                or (HIDE_ON_BA_ZERO and ba_zero)
            )
            if is_dying and not include_dying:
                continue
            out.append({
                "index": i, "row": row, "type": ztype,
                "name": ZOMBIE_NAMES[ztype], "phase": phase,
                "x": x, "y": y, "hp": hp, "hp_max": hp_max, "helm": helm, "shield": shield,
                "dead": dead, "ba": b_ba, "dying": is_dying,
            })
        out.sort(key=lambda z: (z["row"], -z["x"]))
        return out

    def plants(self):
        """返回所有存活植物 dict 列表, 按行和列排序。"""
        st = self.state()
        if not st or not st.get("board"):
            return []
        pptr = st.get("plant_ptr") or 0
        pmax = st.get("plant_max") or 0
        if not pptr or pmax <= 0 or pmax > 200:
            return []
        data = self._read(pptr, pmax * PLANT_STRIDE)
        if not data:
            return []
        out = []
        for i in range(pmax):
            base = i * PLANT_STRIDE
            if len(data) < base + PLANT_STRIDE:
                break
            typ = struct.unpack_from("<i", data, base + P_TYPE)[0]
            row = struct.unpack_from("<i", data, base + P_ROW)[0]
            col = struct.unpack_from("<i", data, base + P_COL)[0]
            hp, max_hp = struct.unpack_from("<ii", data, base + P_HP)
            if typ < 0 or typ >= len(PLANT_NAMES) or row < 0 or row > 5 or col < 0 or col > 8:
                continue
            if hp <= 0 or max_hp <= 0 or hp > 100000 or max_hp > 100000:
                continue
            x, y = struct.unpack_from("<ii", data, base + P_X)
            out.append({
                "index": i, "row": row, "col": col, "type": typ,
                "name": PLANT_NAMES[typ], "x": x, "y": y,
                "hp": hp, "max_hp": max_hp,
            })
        out.sort(key=lambda p: (p["row"], p["col"]))
        return out

    def set_sun(self, value=SUN_TARGET):
        """把阳光设为指定值, 成功返回新值。"""
        st = self.state()
        board = st.get("board") if st else 0
        if not board:
            return None
        if not self._write_i32(board + OFF_SUN, value):
            return None
        return self.read_i32(board + OFF_SUN)

    def weaken_zombies(self):
        """所有存活僵尸本体血量置 1、防具/护盾清零, 下一次攻击即可击杀。"""
        st = self.state()
        board = st.get("board") if st else 0
        if not board:
            return 0
        zptr = st.get("zombie_ptr") or 0
        if not zptr:
            return 0
        n = 0
        for z in self.zombies():
            off = zptr + z["index"] * ZOMBIE_STRIDE
            if self._write_i32(off + Z_BODY_HP, 1):
                self._write_i32(off + Z_HELM_HP, 0)
                self._write_i32(off + Z_SHIELD_HP, 0)
                self._write_i32(off + Z_HELM_MAX, 0)
                self._write_i32(off + Z_SHIELD_MAX, 0)
                n += 1
        return n

    def heal_plants(self, invincible=False):
        """植物回满血; invincible=True 时把血量/上限都设为 9999。"""
        st = self.state()
        board = st.get("board") if st else 0
        if not board:
            return 0
        pptr = st.get("plant_ptr") or 0
        if not pptr:
            return 0
        n = 0
        for p in self.plants():
            off = pptr + p["index"] * PLANT_STRIDE
            target = PLANT_INVINCIBLE_HP if invincible else p["max_hp"]
            if self._write_i32(off + P_HP, target):
                if invincible:
                    self._write_i32(off + P_MAX_HP, PLANT_INVINCIBLE_HP)
                n += 1
        return n


def find_game_hwnd(pid):
    """按 PID 找游戏主窗口 (取客户区最大的可见顶层窗口)。"""
    import win32process
    found = []

    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
            _, wpid = win32process.GetWindowThreadProcessId(hwnd)
            if wpid == pid:
                l, t, r, b = win32gui.GetClientRect(hwnd)
                found.append(((r - l) * (b - t), hwnd))
        return True

    win32gui.EnumWindows(cb, None)
    if not found:
        return None
    found.sort(reverse=True)
    return found[0][1]


def run_overlay(pvz):
    """建立透明置顶 tkinter 浮窗, 以 ~30ms 周期跟随游戏窗口绘制。"""
    import tkinter as tk

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    transparent = "#010101"
    root.configure(bg=transparent)
    root.attributes("-transparentcolor", transparent)
    canvas = tk.Canvas(root, bg=transparent, highlightthickness=0, bd=0)
    canvas.pack(fill="both", expand=True)

    ui = {"zombie": True, "plant": False, "msg": "", "msg_until": 0.0}
    keys = {}
    user32 = ctypes.windll.user32
    last_attach = [0.0]

    def key_pressed(vk):
        down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
        prev = keys.get(vk, False)
        keys[vk] = down
        return down and not prev

    def set_msg(text):
        ui["msg"] = text
        ui["msg_until"] = time.time() + 2.5

    def draw_outlined_text(x, y, text, fill, font, anchor="sw"):
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            canvas.create_text(x + dx, y + dy, text=text, anchor=anchor,
                               fill=TEXT_OUTLINE, font=font)
        canvas.create_text(x, y, text=text, anchor=anchor, fill=fill, font=font)

    print("透视浮窗已启动: 请保持游戏窗口可见 (F12 或关闭控制台结束)")

    def tick():
        try:
            hwnd = find_game_hwnd(pvz.pid) if pvz.pm else None
            if not hwnd:
                root.withdraw()
                now = time.time()
                if now - last_attach[0] > 2.0:
                    last_attach[0] = now
                    pvz.attach()
                root.after(300, tick)
                return
            l, t = win32gui.ClientToScreen(hwnd, (0, 0))
            _, _, cw, ch = win32gui.GetClientRect(hwnd)
            if cw <= 0 or ch <= 0:
                root.withdraw()
                root.after(300, tick)
                return
            root.geometry("%dx%d+%d+%d" % (cw, ch, l, t))
            root.deiconify()
            canvas.delete("all")
            sx, sy = cw / float(CLIENT_W), ch / float(CLIENT_H)
            font_sz = max(9, int(round(9 * min(sx, sy))))
            font_cfg = ("Microsoft YaHei", font_sz, "bold")
            hud_font = ("Microsoft YaHei", max(9, int(round(10 * min(sx, sy)))), "bold")

            st = pvz.state() or {}
            board_ok = bool(st.get("board"))
            sun = st.get("sun", 0) if board_ok else 0
            level = st.get("level", 0) if board_ok else 0
            zs = pvz.zombies() if board_ok else []
            ps = pvz.plants() if board_ok else []

            # ---- 全局快捷键 ----
            if key_pressed(VK_F1):
                ui["zombie"] = not ui["zombie"]
                set_msg("F1 僵尸透视: " + ("开" if ui["zombie"] else "关"))
            if key_pressed(VK_F2):
                ui["plant"] = not ui["plant"]
                set_msg("F2 植物透视: " + ("开" if ui["plant"] else "关"))
            if key_pressed(VK_F3):
                n = pvz.weaken_zombies()
                set_msg("F3 僵尸残血(一击必杀): %d 只" % n)
            if key_pressed(VK_F4):
                v = pvz.set_sun(SUN_TARGET)
                set_msg(("F4 阳光 -> %d" % v) if v is not None else "F4 未进入关卡")
            if key_pressed(VK_F5):
                n = pvz.heal_plants(False)
                set_msg("F5 植物回满血: %d 株" % n)
            if key_pressed(VK_F6):
                n = pvz.heal_plants(True)
                set_msg("F6 植物无敌(%d血): %d 株" % (PLANT_INVINCIBLE_HP, n))
            if key_pressed(VK_F12):
                root.destroy()
                return

            # ---- 植物透视 ----
            if board_ok and ui["plant"]:
                for p in ps:
                    px, py = int(p["x"] * sx), int(p["y"] * sy)
                    x0, y0 = px - int(8 * sx), py - int(22 * sy)
                    x1, y1 = px + int(72 * sx), py + int(78 * sy)
                    hurt = p["hp"] < p["max_hp"]
                    color = COLOR_PLANT_HURT if hurt else COLOR_PLANT
                    canvas.create_rectangle(x0, y0, x1, y1, outline=color, width=1)
                    label = "%s %d/%d" % (p["name"], p["hp"], p["max_hp"])
                    draw_outlined_text(x0, max(0, y0 - 1), label, color, font_cfg, anchor="sw")
                    ratio = max(0.0, min(1.0, p["hp"] / float(p["max_hp"])))
                    by0, by1 = y1 + 1, y1 + max(4, int(4 * sy))
                    canvas.create_rectangle(x0, by0, x1, by1, outline=color)
                    if ratio > 0:
                        canvas.create_rectangle(x0, by0, x0 + int((x1 - x0) * ratio), by1,
                                                fill=color, outline="")

            # ---- 僵尸透视 ----
            if board_ok and ui["zombie"]:
                for z in zs:
                    w, h = BOX_SIZE.get(z["type"], DEFAULT_BOX)
                    x, y = z["x"] + BOX_OFFSET_X, z["y"]
                    armor = z["helm"] + z["shield"]
                    label = "%s R%d HP:%d/%d" % (z["name"], z["row"] + 1, z["hp"], z["hp_max"])
                    if armor > 0:
                        label += "+%d" % armor
                    if z["type"] in THREAT_TYPES:
                        color = COLOR_SPECIAL
                    elif armor > 0:
                        color = COLOR_ARMOR
                    else:
                        color = COLOR_NORMAL
                    if x > CLIENT_W:
                        # 还没进屏幕的僵尸: 在屏幕右缘画箭头 + 距离
                        ay = int(min(max(y, 20), CLIENT_H - 20) * sy)
                        ax = cw - 8
                        canvas.create_polygon(
                            ax, ay,
                            ax - int(14 * sx), ay - int(10 * sy),
                            ax - int(14 * sx), ay + int(10 * sy),
                            fill=color, outline="#ffffff",
                        )
                        draw_outlined_text(
                            ax - int(20 * sx), ay,
                            "%s R%d 距%.0f" % (z["name"], z["row"] + 1, x - CLIENT_W),
                            color, font_cfg, anchor="e",
                        )
                    else:
                        x0, y0 = int(x * sx), int(y * sy)
                        x1, y1 = int((x + w) * sx), int((y + h) * sy)
                        canvas.create_rectangle(x0, y0, x1, y1, outline=color, width=2)
                        draw_outlined_text(x0, max(0, y0 - 2), label, color, font_cfg, anchor="sw")
                        ratio = max(0.0, min(1.0, z["hp"] / float(z["hp_max"] or 270)))
                        by0, by1 = y1 + 1, y1 + max(4, int(4 * sy))
                        canvas.create_rectangle(x0, by0, x1, by1, outline=color)
                        if ratio > 0:
                            canvas.create_rectangle(x0, by0, x0 + int((x1 - x0) * ratio), by1,
                                                    fill=color, outline="")

            # ---- HUD ----
            if board_ok:
                hurt_n = sum(1 for p in ps if p["hp"] < p["max_hp"])
                hud = "PvZ外挂 | 阳光:%d | 关卡:%d | 僵尸:%d | 植物:%d(被啃:%d)" % (
                    sun, level, len(zs), len(ps), hurt_n)
            else:
                hud = "PvZ外挂 | 等待进入关卡..."
            draw_outlined_text(8, 6, hud, "#ffffff", hud_font, anchor="nw")
            hints = "F1 僵尸透视  F2 植物透视  F3 僵尸残血  F4 阳光最大值  F5 植物回满血  F6 植物最大血  F12 退出"
            draw_outlined_text(8, ch - 6, hints, "#9be7ff", font_cfg, anchor="sw")
            if ui["msg"] and time.time() < ui["msg_until"]:
                draw_outlined_text(8, ch - 26, ui["msg"], "#ffe066", hud_font, anchor="sw")
            root.after(30, tick)
        except Exception as e:
            print("tick error:", e)
            root.after(500, tick)

    root.after(10, tick)
    root.mainloop()


def main():
    """程序入口: 初始化 DPI、附加进程, 并按参数分流到 info / watch / 浮窗。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    flags = set(a.lower() for a in sys.argv[1:])
    enable_dpi_awareness()
    pvz = PvZ()
    attached = pvz.attach()
    mode = next((a for a in sys.argv[1:] if a in ("--info", "--watch")), "")

    if not attached:
        print("未找到运行中的植物大战僵尸 (popcapgame1/2.exe / PlantsVsZombies.exe)。")
        if mode:
            print("请先通过 Steam 启动游戏并进入关卡。")
            if getattr(sys, "frozen", False) or "--pause" in flags:
                try:
                    input("按回车键退出...")
                except Exception:
                    pass
            return 1
        print("浮窗已启动, 等待游戏启动并进入关卡...")

    if mode == "--info":
        print("进程:", pvz.proc_name, "pid:", pvz.pid)
        st = pvz.state()
        print("状态:", st)
        zs = pvz.zombies()
        print("存活僵尸:", len(zs))
        for z in zs:
            print("  #%d %s row=%d x=%.1f y=%.1f phase=%d hp=%d/%d helm=%d shield=%d" % (
                z["index"], z["name"], z["row"], z["x"], z["y"], z["phase"],
                z["hp"], z["hp_max"], z["helm"], z["shield"]))
        ps = pvz.plants()
        print("存活植物:", len(ps))
        for p in ps:
            print("  #%d %s row=%d col=%d x=%d y=%d hp=%d/%d" % (
                p["index"], p["name"], p["row"], p["col"], p["x"], p["y"],
                p["hp"], p["max_hp"]))
        return 0

    if mode == "--watch":
        try:
            while True:
                st = pvz.state() or {}
                zs = pvz.zombies()
                ps = pvz.plants()
                print("%s sun=%s level=%s 僵尸=%d 植物=%d" % (
                    time.strftime("%H:%M:%S"), st.get("sun"), st.get("level"),
                    len(zs), len(ps)))
                for z in zs:
                    print("  僵尸 %s row=%d x=%.1f y=%.1f hp=%d/%d helm=%d shield=%d" % (
                        z["name"], z["row"], z["x"], z["y"], z["hp"], z["hp_max"],
                        z["helm"], z["shield"]))
                for p in ps:
                    print("  植物 %s row=%d col=%d hp=%d/%d" % (
                        p["name"], p["row"], p["col"], p["hp"], p["max_hp"]))
                time.sleep(1)
        except KeyboardInterrupt:
            return 0

    run_overlay(pvz)
    return 0


def _entry():
    argv = sys.argv
    ensure_admin(argv)
    try:
        rc = main()
    except Exception as exc:
        print("运行出错:", exc)
        rc = 1
    if "--pause" in [a.lower() for a in argv[1:]]:
        try:
            input("按回车键退出...")
        except Exception:
            pass
    return rc


if __name__ == "__main__":
    raise SystemExit(_entry())
