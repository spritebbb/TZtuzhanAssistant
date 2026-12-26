# -*- coding: utf-8 -*-
"""工作区插件的统一执行工具（``plugins/workspace/_exec.py``）。

``run_command`` + ``run_python`` 合并成一个 ``run``
-------------------------------------------------
两个工具的安全闸门、超时与取消语义、输出截断、kill 进程树全是一模一样的，
只有「怎么把这次执行塞进子进程」不同。合并后模型只需要记一个入口（``mode``
区分 shell / python），用户确认框里也只出现一种高危项。

**安全级别一个字都没降**：仍然是 ``category="run"`` / ``danger_level="high"`` /
``needs_confirm=True``，四道闸门全在——

1. 插件配置闸门（``enable_exec=False`` 直接拦，整类能力可以关掉）；
2. 命令黑名单 ``check_command`` / 代码静态扫描（危险模块、反射逃逸链）；
3. 工作目录白名单 ``check_cwd``（两个模式都支持 ``cwd``）；
4. 用户逐次确认（由 ToolRegistry 的确认钩子把关，不在这里做）。

诚实声明（python 模式）：这不是隔离沙箱——代码以本机当前用户权限运行，反射/
逃逸链无法被黑名单完全封死，等同本机权限。真正的高危操作由确认钩子把关。
"""
from __future__ import annotations

import asyncio
import os
import sys

from backend.tools.base import tool_failure
from backend.tools.safety import check_command, check_cwd

from . import _common

#: 反射逃逸链上的危险属性名（访问即拒绝）。
_FORBIDDEN_ATTRS = frozenset({
    "__class__", "__bases__", "__mro__", "__subclasses__",
    "__globals__", "__builtins__", "__builtin__", "__loader__",
    "__init__", "__dict__", "__code__", "__getattribute__",
})

#: python 模式禁止导入的模块（能让黑名单整体失效的逃逸通道）。
_RESTRICTED_MODULES = (
    "os", "subprocess", "shutil", "socket", "ctypes", "importlib",
    "multiprocessing", "threading", "signal", "code", "codeop",
    "pty", "fcntl", "mmap", "crypt", "grp", "pwd",
)

#: 子进程内的受限执行模板：白名单 builtins + stdout 捕获 + JSON stdin 传 code。
#: 用 stdin 而不是命令行参数：避免超长代码顶到命令行长度上限，也省掉转义问题。
_RUN_CHILD_SRC = (
    "import sys, io, json, traceback as _tb\n"
    "_SAFE = ['__build_class__','__name__','abs','all','any','bool','bytes','chr','dict',"
    "'divmod','enumerate','filter','float','format','frozenset','hash','hex','int',"
    "'isinstance','issubclass','iter','len','list','map','max','min','oct','ord','pow',"
    "'print','range','repr','reversed','round','set','slice','sorted','str','sum','tuple','zip']\n"
    "_b = sys.modules['builtins']\n"
    "safe = {k: getattr(_b, k) for k in _SAFE if hasattr(_b, k)}\n"
    "code = json.load(sys.stdin)['code']\n"
    "buf = io.StringIO()\n"
    "_old = sys.stdout\n"
    "sys.stdout = buf\n"
    "try:\n"
    "    g = {'__builtins__': safe}\n"
    "    exec(code, g, g)\n"
    "    out = buf.getvalue()\n"
    "    sys.stdout = _old\n"
    "    print(out if out.strip() else '（执行成功，无输出）')\n"
    "except BaseException as e:\n"
    "    sys.stdout = _old\n"
    "    print(f'（执行错误：{e}\\n{_tb.format_exc()[:500]}）')\n"
    "    raise SystemExit(1)\n"
)

#: Windows cmd 内建命令（没有独立 .exe，CreateProcess 直接启动必然 FileNotFoundError；
#: 命中这些命令时改经 ``cmd /c <原命令>`` 执行）。
_WIN_CMD_BUILTINS = frozenset({
    "assoc", "break", "call", "cd", "chdir", "cls", "color", "copy", "date",
    "del", "dir", "echo", "endlocal", "erase", "exit", "for", "ftype", "goto",
    "if", "md", "mkdir", "mklink", "move", "path", "pause", "popd", "prompt",
    "pushd", "rd", "rem", "ren", "rename", "rmdir", "set", "setlocal", "shift",
    "start", "time", "title", "type", "ver", "verify", "vol", "where",
})


def _cmd_builtin(command: str) -> bool:
    """判断命令是否命中 Windows cmd 内建（取首个 token，不处理引号内空格场景）。"""
    text = (command or "").strip()
    if not text:
        return False
    return text.lstrip().split(None, 1)[0].lower() in _WIN_CMD_BUILTINS


def _effective_timeout(raw: int, key: str) -> int:
    """单次超时夹在 ``[1, 配置上限]``：0/负数/非数字一律按配置上限走。"""
    upper = max(1, _common.config_int(key))
    try:
        value = int(raw or 0)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        return upper
    return max(1, min(upper, value))


async def _kill_tree(proc: asyncio.subprocess.Process | None) -> None:
    """终止子进程及其孙进程（Windows 用 taskkill /T，其他平台 kill 进程组）。"""
    if proc is None:
        return
    try:
        if os.name == "nt":
            # /T 连子进程树一起结束，/F 强制。不用 proc.kill：子进程若再 spawn
            # 孙进程，只杀父进程会留孤儿。
            kill = await asyncio.create_subprocess_exec(
                "taskkill", "/PID", str(proc.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await kill.wait()
        else:
            proc.kill()
    except Exception:  # noqa: BLE001 —— 兜底再试一次直接 kill
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        await proc.wait()
    except Exception:  # noqa: BLE001
        pass


def _combine_output(stdout: bytes | None, stderr: bytes | None) -> str:
    """合并 stdout/stderr（stderr 只留前 500 字符，避免刷屏）。"""
    out = stdout.decode("utf-8", errors="replace") if stdout else ""
    err = stderr.decode("utf-8", errors="replace")[:500] if stderr else ""
    if err and err.strip():
        out = (out + f"\n（stderr: {err.strip()}）") if out else f"（stderr: {err.strip()}）"
    return out


# --------------------------------------------------------------------------- #
# shell 模式
# --------------------------------------------------------------------------- #


async def _run_shell(command: str, cwd: str, timeout: int) -> str:
    ok, err = check_command(command)
    if not ok:
        return tool_failure(err)
    cwd_ok, cwd_err = check_cwd(cwd)
    if not cwd_ok:
        return tool_failure(cwd_err)
    import shlex

    try:
        args = shlex.split(command, posix=False)
    except ValueError as e:
        return tool_failure(f"（命令解析失败：{e}）")
    if not args:
        return tool_failure("（空的命令）")
    if os.name == "nt" and _cmd_builtin(command):
        # 内建命令没有独立 exe；黑名单在进入本分支前已经检查过
        args = ["cmd", "/c", command]

    limit = _effective_timeout(timeout, "command_timeout")
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd or None,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=limit)
        output = _combine_output(stdout, stderr)
        if proc.returncode:
            return tool_failure(output or f"（命令执行失败，退出码 {proc.returncode}）")
        if not output:
            return "（命令执行成功，无输出）"
        return _common.truncate_middle(output, _common.config_int("max_output_chars"))
    except asyncio.TimeoutError:
        await _kill_tree(proc)
        return tool_failure(f"（命令执行超时（>{limit}s），已终止）")
    except asyncio.CancelledError:
        await _kill_tree(proc)
        raise
    except FileNotFoundError:
        return tool_failure("（命令未找到：请检查命令是否可用）")
    except Exception as e:  # noqa: BLE001
        return tool_failure(f"（命令执行失败：{e}）")


# --------------------------------------------------------------------------- #
# python 模式
# --------------------------------------------------------------------------- #


def _scan_code(code: str) -> str:
    """静态扫描：危险模块导入 + 反射逃逸链；返回空串表示通过。"""
    import ast

    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"（代码语法错误：{e}）"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _RESTRICTED_MODULES or any(
                    alias.name.startswith(module + ".") for module in _RESTRICTED_MODULES
                ):
                    return f"（不允许使用 {alias.name} 模块）"
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module and (module in _RESTRICTED_MODULES or any(
                module.startswith(prefix + ".") for prefix in _RESTRICTED_MODULES
            )):
                return f"（不允许使用 {module} 模块）"
        elif isinstance(node, ast.Attribute):
            if node.attr in _FORBIDDEN_ATTRS:
                return f"（不允许访问 {node.attr}（反射逃逸防护））"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "getattr":
            # getattr(obj, "__xxx__") 同样是反射通道：
            # - 第二参数是字符串字面量且命中名单 → 拒；
            # - 第二参数非常量（拼接/变量，如 "__cla"+"ss__"）→ 一律拒绝（宁可错杀）
            if len(node.args) >= 2:
                second = node.args[1]
                if isinstance(second, ast.Constant):
                    if isinstance(second.value, str) and second.value in _FORBIDDEN_ATTRS:
                        return f"（不允许 getattr 访问 {second.value}）"
                else:
                    return "（不允许动态 getattr（反射逃逸防护））"
    return ""


async def _run_python(code: str, cwd: str, timeout: int) -> str:
    scan_error = _scan_code(code)
    if scan_error:
        return tool_failure(scan_error)
    cwd_ok, cwd_err = check_cwd(cwd)
    if not cwd_ok:
        return tool_failure(cwd_err)

    import json

    wrapper = (
        "import sys, json\n"
        f"exec(compile({_RUN_CHILD_SRC!r}, '<sandbox>', 'exec'), {{'__name__': '__main__'}})\n"
    )
    limit = _effective_timeout(timeout, "python_timeout")
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", wrapper,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd or None,
        )
        payload = json.dumps({"code": code})
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(payload.encode("utf-8")), timeout=limit,
            )
        except asyncio.TimeoutError:
            await _kill_tree(proc)
            return tool_failure(f"（代码执行超时（>{limit}s），已终止）")
        except asyncio.CancelledError:
            await _kill_tree(proc)
            raise
        output = _combine_output(stdout, stderr)
        if proc.returncode:
            return tool_failure(output or f"（代码执行失败，退出码 {proc.returncode}）")
        if not output.strip():
            return "（执行成功，无输出）"
        return _common.truncate_middle(output, _common.config_int("max_output_chars"))
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        return tool_failure(f"（执行失败：{e}）")


# --------------------------------------------------------------------------- #
# 统一入口
# --------------------------------------------------------------------------- #

_MODES = ("shell", "python")


async def run(mode: str = "", command: str = "", code: str = "",
              cwd: str = "", timeout: int = 0) -> str:
    """执行系统命令（``shell``）或 Python 代码（``python``）。

    ``mode`` 可省略：只给 ``code`` 时按 python，其余按 shell。两处宽容归一化
    （``mode="python"`` 但只填了 ``command``，反之亦然）——模型经常把参数放错
    字段，硬失败只会浪费一次往返。
    """
    resolved = (mode or "").strip().lower()
    if not resolved:
        resolved = "python" if (code and not command) else "shell"
    if resolved not in _MODES:
        return tool_failure(f"（不支持的 mode: {mode}，可选 shell / python）")

    if resolved == "python" and not code and command:
        code = command
    elif resolved == "shell" and not command and code:
        command = code
    if not command and not code:
        return tool_failure("（缺少要执行的命令或代码）")

    if not _common.config_bool("enable_exec"):
        return tool_failure("（代码与命令执行已在插件配置中关闭）")

    if resolved == "python":
        if not code:
            return tool_failure("（缺少代码）")
        return await _run_python(code, cwd, timeout)
    if not command:
        return tool_failure("（缺少命令）")
    return await _run_shell(command, cwd, timeout)
