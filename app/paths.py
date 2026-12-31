# -*- coding: utf-8 -*-
"""paths.py —— 全项目唯一的"东西在哪"解析中心。

解析优先级（从高到低）
----------------------
    1. 环境变量   YGO_CLIENT_DIR / YGO_CDB / YGO_NODE / YGO_WINDBOT
    2. config.json（程序目录下，启动器的"设置"页可改）
    3. 自动探测（扫所有盘符的常见位置，识别 YGOPro 和 MDPro3）
    4. 返回 None（由调用方决定是报错还是降级）

探测结果会回写 config.json，所以只有第一次启动慢，之后直接读缓存。

程序目录（HOME）怎么定
----------------------
    · 直接跑 .py          → 本文件所在目录
    · 打包成 exe（frozen）→ exe 所在目录
这一条是"便携版换个位置照样能用"的根本：所有相对路径都挂在 HOME 下。
"""
import json
import os
import sys

# ---------------------------------------------------------------- 程序目录

def _home():
    if getattr(sys, 'frozen', False):          # PyInstaller 等打包场景
        return os.path.dirname(os.path.abspath(sys.executable))
    env = os.environ.get('YGO_TOOL_HOME')
    if env and os.path.isdir(env):
        return os.path.abspath(env)
    return os.path.dirname(os.path.abspath(__file__))


HOME = _home()
CONFIG_PATH = os.path.join(HOME, 'config.json')
CONFIG_VERSION = 1

# ---------------------------------------------------------------- 配置文件

_DEFAULT_CONFIG = {
    'version': CONFIG_VERSION,
    'client_dir': '',      # 客户端根目录
    'cdb': '',             # cards.cdb 完整路径（留空=自动在 client_dir 里找）
    'client_exe': '',      # 客户端 exe（留空=自动）
    'windbot_exe': '',     # 备用对手 WindBot.exe（只有 --opponent windbot 才用）
    'node_exe': '',        # 录像学习要用的 node（留空=自动）
    'python_exe': '',      # 子进程要用的 python（留空=跟随当前解释器）
    'note': '',
}


def load_config():
    """读 config.json；损坏/不存在都返回默认值，绝不抛异常。"""
    cfg = dict(_DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, v in data.items():
                if k in cfg and isinstance(v, str):
                    cfg[k] = v
                elif k not in ('version',):
                    cfg[k] = v          # 未知键原样保留，方便未来加字段
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    """写回 config.json（正斜杠，跨机器拷贝不会因为转义出错）。"""
    out = dict(_DEFAULT_CONFIG)
    out.update({k: v for k, v in (cfg or {}).items()})
    out['version'] = CONFIG_VERSION
    for k in ('client_dir', 'cdb', 'client_exe', 'windbot_exe',
              'node_exe', 'python_exe'):
        if out.get(k):
            out[k] = str(out[k]).replace('\\', '/')
    try:
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        return True
    except OSError:
        return False


def set_value(key, value):
    cfg = load_config()
    cfg[key] = value
    return save_config(cfg)


# ---------------------------------------------------------------- 目录探测

# 常见安装位置（相对每个盘符根）。命中率最高的放前面。
_COMMON_REL = [
    'MyCardLibrary/ygopro',
    'Game/MDPro3',
    'Games/MDPro3',
    'MDPro3',
    '游戏/MDPro3',
    'MyCardLibrary/ygopro2',
    'ygopro',
    'YGOPro',
    'YGOPro2',
    'ygopro2',
    'Games/ygopro',
    'Games/YGOPro',
    '游戏/ygopro',
    'Program Files/ygopro',
    'Program Files (x86)/ygopro',
    'MyCardLibrary/YGOPRO',
]
# 只在这些目录名里找（浅扫用），避免全盘漫游
_LIKELY_NAMES = ('ygopro', 'ygopro2', 'ygopro3', 'ygo', 'mdpro3')


def _has_server(d):
    return os.path.isfile(os.path.join(d, 'AI.Server.exe'))


def game_executable(directory):
    if not directory:
        return None
    for name in ('ygopro.exe', 'MDPro3.exe', 'ygopro_gui.exe', 'ygopro2.exe', 'ygopro人工.exe'):
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            return os.path.abspath(path)
    return None


def _has_client(directory):
    return bool(game_executable(directory) or _has_server(directory))


def set_client_directory(directory):
    cfg = load_config()
    selected = os.path.abspath(directory) if directory else ''
    if os.path.normcase(cfg.get('client_dir') or '') != os.path.normcase(selected):
        cfg['client_exe'] = ''
        cfg['cdb'] = ''
    cfg['client_dir'] = selected
    return save_config(cfg)


def _drives():
    """当前存在的盘符（Windows）。非 Windows 返回 ['/']。"""
    if os.name != 'nt':
        return ['/']
    out = []
    for ch in 'CDEFGHIJKLMNOPQRSTUVWXYZ':
        root = ch + ':/'
        try:
            if os.path.isdir(root):
                out.append(root)
        except OSError:
            continue
    return out


def _shallow_scan(root, depth=2):
    """在 root 下浅层查找游戏目录。

    只做两三层，不递归全盘 —— 全盘扫描在机械盘上要几分钟，用户会以为程序卡死。
    """
    found = []

    def walk(d, left):
        if left <= 0:
            return
        try:
            entries = list(os.scandir(d))
        except OSError:
            return
        for e in entries:
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            nm = e.name.lower()
            if nm.startswith(('$', 'windows', 'system', 'config', 'appdata',
                              'node_modules', '__pycache__', '.git')):
                continue
            if _has_client(e.path):
                found.append(os.path.abspath(e.path))
                continue
            if any(k in nm for k in _LIKELY_NAMES):
                walk(e.path, left - 1)

    walk(root, depth)
    return found


def scan_client_dirs():
    """返回所有找到的游戏目录，去重保序。"""
    seen, out = set(), []

    def add(p):
        if not p:
            return
        p = os.path.abspath(p)
        k = os.path.normcase(p)
        if k in seen:
            return
        seen.add(k)
        out.append(p)

    c = os.environ.get('YGO_CLIENT_DIR')
    if c and _has_client(c):
        add(c)
    cfg = load_config()
    for key in ('client_dir',):
        v = cfg.get(key)
        if v and _has_client(v):
            add(v)
    discovered = []
    for d in _drives():
        for rel in _COMMON_REL:
            p = os.path.join(d, *rel.split('/'))
            if _has_client(p):
                discovered.append(p)
    # Preserve YGOPro as the default when both clients are available.
    for p in sorted(discovered, key=lambda path: not _has_server(path)):
        add(p)
    if not out:                        # 常见位置都没有才浅扫（有代价）
        for d in _drives():
            for p in _shallow_scan(d, 2):
                add(p)
    return out


def client_dir(auto_save=True):
    """客户端根目录。找不到返回 None（不抛异常）。"""
    got = scan_client_dirs()
    if got:
        if auto_save:
            cfg = load_config()
            if cfg.get('client_dir') != got[0]:
                cfg['client_dir'] = got[0]
                save_config(cfg)
        return got[0]
    return None


def server_exe():
    bundled = os.path.join(HOME, 'local_server')
    if _has_server(bundled):
        return os.path.join(bundled, 'AI.Server.exe')
    for directory in scan_client_dirs():
        if _has_server(directory):
            return os.path.join(directory, 'AI.Server.exe')
    return None


# ---------------------------------------------------------------- 卡库

def cdb_path():
    """cards.cdb 完整路径。

    顺序：环境变量 > config > 客户端目录（含 cdb/ 子目录、深度 2 浅找）。
    找不到返回 None —— 调用方（board.py）会降级成"不知道 ATK"继续打，
    这比直接崩掉好：录像学习/查卡名这类功能才真的需要卡库。
    """
    env = os.environ.get('YGO_CDB')
    if env and os.path.isfile(env):
        return os.path.abspath(env)
    cfg = load_config()
    v = cfg.get('cdb')
    if v and os.path.isfile(v):
        return os.path.abspath(v)
    # 在所有找到的客户端目录里收集候选：卡库可能来自另一套安装
    # （实测本机 ygopro/cards.cdb 6.5MB，ygopro2/cdb/cards.cdb 8MB，
    #   后者卡更全 —— 查 ATK/效果文本用大的那份更不容易"查不到卡"）
    cands = []
    for d in scan_client_dirs():
        if os.path.isfile(os.path.join(d, 'MDPro3.exe')):
            for locale in ('zh-CN', 'zh-TW', 'en-US'):
                path = os.path.join(d, 'Data', 'locales', locale, 'cards.cdb')
                if os.path.isfile(path):
                    if not cands:
                        return path
                    cands.append(path)
                    break
        for rel in ('cards.cdb', 'cdb/cards.cdb', 'expansions/cards.cdb',
                    'database/cards.cdb'):
            p = os.path.join(d, *rel.split('/'))
            if os.path.isfile(p):
                cands.append(p)
    if not cands:
        bundled = os.path.join(HOME, 'local_server', 'cards.cdb')
        return bundled if os.path.isfile(bundled) else None
    if cands:
        def score(p):
            try:
                st = os.stat(p)
                return (st.st_size, st.st_mtime)
            except OSError:
                return (0, 0)
        best = max(cands, key=score)
        return best
    return None


def cdb_ok():
    return bool(cdb_path())


# ---------------------------------------------------------------- 客户端 exe

def client_exe():
    """优先使用所选目录中的客户端，兼容旧版自定义可执行文件。"""
    cfg = load_config()
    v = cfg.get('client_exe')
    d = client_dir(auto_save=False)
    if v and os.path.isfile(v):
        configured = os.path.abspath(v)
        if not d or os.path.normcase(os.path.dirname(configured)) == os.path.normcase(d):
            return configured
    if not d:
        return None
    exe = game_executable(d)
    if exe:
        return exe
    try:
        for fn in sorted(os.listdir(d)):
            low = fn.lower()
            if low.endswith('.exe') and low.startswith('ygopro') \
                    and 'server' not in low:
                return os.path.join(d, fn)
    except OSError:
        pass
    return None


def windbot_exe():
    cfg = load_config()
    v = cfg.get('windbot_exe')
    if v and os.path.isfile(v):
        return os.path.abspath(v)
    env = os.environ.get('YGO_WINDBOT')
    if env and os.path.isfile(env):
        return os.path.abspath(env)
    # 只在客户端目录附近找（便携包可以把 windbot 放进来）
    for rel in ('windbot/WindBot.exe', 'WindBot/WindBot.exe', 'WindBot.exe'):
        p = os.path.join(HOME, *rel.split('/'))
        if os.path.isfile(p):
            return p
    # 🔴 再到**游戏客户端目录**里找。这是最常见的实际位置
    #    （<客户端>/WindBot/WindBot.exe），但以前漏了这一步 ⇒ windbot_exe()
    #    恒为 None ⇒ 启动器「③ 模拟对手」一按就起不来。
    #    auto_save=False：只是探测路径，不要顺手改用户的 config。
    try:
        cd = client_dir(auto_save=False)
    except Exception:
        cd = None
    if cd:
        for rel in ('WindBot/WindBot.exe', 'windbot/WindBot.exe', 'WindBot.exe'):
            p = os.path.join(cd, *rel.split('/'))
            if os.path.isfile(p):
                return p
    return None


# ---------------------------------------------------------------- 目录

def deck_dir():
    """卡组目录（项目自带副本，可自由增删 .ydk）。"""
    return os.path.join(HOME, 'duel_decks')


def deck_index():
    return os.path.join(deck_dir(), 'index.json')


def client_deck_dir():
    """客户端自己的卡组目录（"从客户端导入"的默认来源）。"""
    d = client_dir(auto_save=False)
    if not d:
        return None
    p = os.path.join(d, 'Deck' if os.path.isfile(os.path.join(d, 'MDPro3.exe')) else 'deck')
    return p if os.path.isdir(p) else None


def replay_src():
    """客户端写录像的目录。"""
    d = client_dir(auto_save=False)
    if not d:
        return None
    for rel in ('Replay', 'replay', 'replays'):
        p = os.path.join(d, rel)
        if os.path.isdir(p):
            return p
    return os.path.join(d, 'replay')


def replay_out():
    return os.path.join(HOME, '录像')


def replay_files(root=None, recursive=True):
    """录像目录里的 .yrp 清单（**含子目录**）。

    🔴 为什么必须递归：MyCard 的录像目录下面常有按卡组分的子目录
       （实测 `replay\\201103六武众\\` 里就有 7 盘），
       而老代码只用 `os.listdir(root)` 扫顶层 ⇒ 子目录里的录像
       **永远不会被分析**，用户以为"没录上"或"分析漏了"。
       ⇒ 默认递归；`recursive=False` 时只看顶层（老行为）。

    🔴 排序要稳定：`(相对路径, 文件名)` 排序 ⇒ 同名文件在不同子目录里
       也有确定先后，输出可复现。
    """
    root = root or replay_src()
    if not root or not os.path.isdir(root):
        return []
    out = []
    if recursive:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for fn in sorted(filenames):
                if fn.lower().endswith('.yrp') and not fn.startswith('_'):
                    out.append(os.path.join(dirpath, fn))
    else:
        for fn in sorted(os.listdir(root)):
            if fn.lower().endswith('.yrp') and not fn.startswith('_'):
                out.append(os.path.join(root, fn))
    return sorted(out, key=lambda p: (os.path.relpath(p, root).lower(), p))


def replay_subdirs(root=None):
    """录像目录下的子目录（用于界面提示"这批录像分了几组"）。"""
    root = root or replay_src()
    if not root or not os.path.isdir(root):
        return []
    try:
        return sorted(d for d in os.listdir(root)
                      if os.path.isdir(os.path.join(root, d)))
    except OSError:
        return []


def learned_dir():
    return os.path.join(HOME, 'combo_skills', 'learned')


def generated_dir():
    """自动生成的卡组战术包目录（skill_gen.py 的产出，后台还会再读一遍）。"""
    return os.path.join(HOME, 'combo_skills', 'generated')


def combo_dir():
    return os.path.join(HOME, 'combo_skills', 'combos')


def combo_notes_dir():
    return os.path.join(HOME, 'combo_notes')


def log_dir():
    return os.path.join(HOME, 'logs')


# ---------------------------------------------------------------- 解释器 / node

def _fix_pythonw(p):
    """pythonw.exe 没有控制台；子进程要把 stdout 接进管道，用 python.exe 更稳。"""
    if p and os.path.basename(p).lower() == 'pythonw.exe':
        alt = os.path.join(os.path.dirname(p), 'python.exe')
        if os.path.isfile(alt):
            return alt
    return p


def python_exe():
    """跑子进程用的 python（launcher 里所有脚本都靠它）。

    便携版里 sys.executable 就是包内的 runtime/python/python.exe —— 天然正确。
    """
    cfg = load_config()
    v = cfg.get('python_exe')
    if v and os.path.isfile(v):
        return os.path.abspath(v)
    return _fix_pythonw(sys.executable)


def node_exe():
    """录像学习（yrp_route.js）要用的 node。找不到返回 None。"""
    env = os.environ.get('YGO_NODE')
    if env and os.path.isfile(env):
        return os.path.abspath(env)
    cfg = load_config()
    v = cfg.get('node_exe')
    if v and os.path.isfile(v):
        return os.path.abspath(v)
    # 便携包自带
    for rel in ('runtime/node/node.exe', 'node/node.exe', 'runtime/node.exe'):
        p = os.path.join(HOME, *rel.split('/'))
        if os.path.isfile(p):
            return p
    import shutil
    p = shutil.which('node')
    if p:
        return p
    return None


# ---------------------------------------------------------------- 自检

def status():
    """给启动器"设置"页显示的一行行状态。"""
    d = client_dir(auto_save=False)
    return [
        ('程序目录', HOME, os.path.isdir(HOME)),
        ('游戏目录', d or '（没找到）', bool(d)),
        ('对战服务端', (server_exe() or '（没找到）'), bool(server_exe())),
        ('卡牌数据库', (cdb_path() or '（没找到，牌技守将会降级）'), cdb_ok()),
        ('客户端程序', (client_exe() or '（没找到，需手动指定）'), bool(client_exe())),
        ('卡组目录', deck_dir(), os.path.isdir(deck_dir())),
        ('录像来源', (replay_src() or '（没找到）'),
         bool(replay_src() and os.path.isdir(replay_src()))),
        ('录像输出', replay_out(), os.path.isdir(replay_out())),
        ('node（录像学习）', (node_exe() or '（没找到，录像学习不可用）'),
         bool(node_exe())),
        ('配置文件', CONFIG_PATH, os.path.isfile(CONFIG_PATH)),
    ]


if __name__ == '__main__':
    for k, v, ok in status():
        print('%-4s %-14s %s' % ('OK' if ok else '--', k, v))
