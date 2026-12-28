"""通过 `claude -p` 调用模型 —— **无需 API key**。

用现有的 Claude Code 登录，是官方文档指定的「从其它语言驱动同一 agent loop」
的方式: 以子进程运行 CLI，加 `-p` 与 `--output-format json`。

计费: 2026-06-15 起 `claude -p` 的用量**不计入订阅的交互式额度池**，而是消耗
每档订阅附带的月度 Agent SDK credit（Pro $20 / Max 5x $100 / Max 20x $200，
按标准 API 费率）。响应里的 `total_cost_usd` 因此是真实开销，值得累计上报 ——
一篇研报大约 $0.05，但驳回重写与后续的多空辩论会成倍增加。

注意: 官方限制第三方产品对外提供 claude.ai 登录/额度。**自用没问题**，
若要做成产品分发给他人，须改用 API key。
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

# 撰写一篇九节研报的提示词已有两万余字（可引用事实清单 + 宏观/行业/
# 产业链/战略/可比/一致预期六段摘要 + 年报摘录），实测 300s 不够用 ——
# 长电那一轮就死在这里，而它不是逻辑问题，纯粹是没给够时间。
DEFAULT_TIMEOUT = 900

# **子调用不读用户级设置**（spec 2026-12-09 ①）。`claude -p` 默认加载 ~/.claude/settings.json：
# 交互用的输出风格（Explanatory 的「★ Insight」块漏进补丁，ADBE 宏观第 2 轮补丁被判格式致命）、
# 插件的会话钩子与技能清单（每次调用多 1.6 万 token）。只读项目级与本地设置。
SETTING_SOURCES = "project,local"
# 不读用户设置之后，模型与思考档就得写在代码里 —— 此前流水线用的 sonnet / medium 全是从用户
# 设置继承的，只关掉用户设置会悄悄换成 CLI 的默认模型（实测是 opus）。调用方显式传 model 照旧覆盖。
DEFAULT_MODEL = "sonnet"
DEFAULT_EFFORT = "medium"
Runner = Callable[[list[str], str, int], str]


class ClaudeCliError(Exception):
    """claude -p 调用失败。"""


class NotAuthenticated(ClaudeCliError):
    """登录已过期 —— 解法明确，单列一类便于调用方给出准确提示。"""


class SessionGone(ClaudeCliError):
    """材料会话开不成或找不到了 —— 只有这一类可以退回整份发送（`shared`）；额度用尽、登录过期不是。"""


class NoAnswer(ClaudeCliError):
    """返回空正文，或不是 JSON。开材料会话时遇到它就改为整份发送，不让整个阶段停下。"""


@dataclass(frozen=True)
class Base:
    """只放材料的会话。`cost` 是开它花的钱：从它分叉的调用，CLI 报的花费是**累计值**，要减掉这一份。"""
    sid: str
    cost: float


class ClaudeCliTimeout(ClaudeCliError):
    """调用超时 —— **单独一类，不等于传输故障。**

    超时是否值得重试取决于**瓶颈在输入还是输出**:

      · 撰写正文: 提示词两万余字（可引用事实 + 六段摘要 + 年报摘录），
        长度是固定的，超时意味着这个提示词本身跑不完 —— 重试三次只是
        45 分钟静默等待。
      · 填判断项: 要为 7~8 个因子 × 5 年 × 3 档生成几十行结构化文本，是
        全链路**输出最长**的一次调用，而生成速度会波动 —— 重试很可能过。

    实测（生益科技全流程，2026-10-06）: 第一阶段只差判断项这最后一步，
    900s 超时，整轮 $11.09 作废 —— brief 与 debate 都已落盘、5 项挑战全部
    回写，但没有判断项就进不了第二阶段，而流水线没有续跑点。

    所以重试与否**由调用方声明**（`make_client(retry_timeout=True)`），
    默认不重试。按异常类型区分而不是匹配错误文本: 文本会变，类型不会。
    """


class ClaudeCliTransient(ClaudeCliError):
    """传输层故障 —— 什么都没说明，值得重试。

    与「模型写出了不合规的东西」必须分开。实测事故（600183 第四轮）:
    撰写正文时连接在模型吐字中途断开，full.py 的
    `except (AnalystRefused, ClaudeCliError)` 把它和模型被驳回一视同仁
    地吞掉，整个撰写+辩论阶段作废——而此前最贵的采集层已经花完了钱。

    `AnalystRefused` 带着信息（模型确实写了，而它不合规，且 write_body
    内部已重试三次），连接中断不带任何信息。
    """


# 判为「可重试」的错误文本白名单。
#
# **白名单而非黑名单是有意的: 兜底值是「不重试」。** 认不出来的错误按
# 确定性失败处理，代价是如实报告一次失败；反过来默认重试，会把确定性
# 的失败（提示词过长、模型拒答）伪装成偶发故障，而且每次重试都在花钱。
# 这与 research._mark 那次事故同一条教训——兜底值该选最弱的那个断言。
#
# 超时不在白名单里: 默认 900s，重试三次等于 45 分钟无声等待，而超时的
# 常见原因（提示词太长）重试也不会变。
_TRANSIENT = re.compile(
    r"connection closed|connection reset|connection error|connection aborted"
    r"|socket hang up|network error|stream (?:error|closed)|unexpected eof"
    # 实测到的两种措辞都带「响应被截断」的意思，且都以
    # 「The response above may be incomplete.」收尾:
    #   · Connection closed mid-response（第四轮，撰写正文）
    #   · Response stalled mid-stream（第五轮，多空辩论）
    # 第一次只按第一种措辞建白名单，第二种就漏了——**一个样本建的白名单
    # 只覆盖一个样本**。这里按「截断」这个共同语义收口，而不是再贴一条
    # 字面量。
    r"|mid-stream|mid-response|stalled|may be incomplete"
    r"|\b50[0234]\b|bad gateway|service unavailable|gateway timeout"
    r"|overloaded|please try again",
    re.I)


def parse_result(raw: str) -> tuple[str, float]:
    """解析 --output-format json 的输出，返回 (正文, 花费美元)。"""
    try:
        d = json.loads(raw)
    except json.JSONDecodeError as e:
        if "No conversation found" in raw:
            raise SessionGone(raw.strip()[:200]) from e
        raise NoAnswer(f"claude 未返回 JSON，原始输出：{raw[:300]}") from e

    text = str(d.get("result") or "")
    if d.get("is_error"):
        if "No conversation found" in text:
            raise SessionGone(text[:200])
        if "authenticate" in text.lower() or "oauth" in text.lower():
            raise NotAuthenticated(
                f"Claude Code 登录已过期：{text}\n"
                "请在你自己的终端运行 `claude`，按提示 /login 重新登录后重试。"
            )
        if _TRANSIENT.search(text):
            raise ClaudeCliTransient(f"claude 返回错误：{text[:300]}")
        raise ClaudeCliError(f"claude 返回错误：{text[:300]}")

    if not text.strip():
        raise NoAnswer("claude 返回空结果。")
    return text, float(d.get("total_cost_usd") or 0.0)


def _session_id(raw: str) -> str:
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return ""
    return str(d.get("session_id") or "") if isinstance(d, dict) else ""


def _own_cost(cost: float, base: Base | None) -> float:
    """分叉的调用减去母会话那一份（CLI 报的是累计值，2026-12-21 实测）。报得比母会话还少，说明 CLI
    改成只报本次了，照原值记。"""
    if base is None or cost < base.cost - 1e-6:      # 1e-6：浮点误差不能让母会话再记一遍
        return cost
    return max(0.0, cost - base.cost)


_USAGE = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def parse_usage(raw: str) -> dict:
    """从 CLI 的 JSON 里取用量四项与花费（成功、出错的响应都带）；解析不了给空字典。"""
    try:
        d = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    u = d.get("usage") if isinstance(d.get("usage"), dict) else {}
    out = {k: int(u.get(k) or 0) for k in _USAGE}
    # 缓存写入分两档计价（5 分钟 1.25 倍、1 小时 2 倍），CLI 给了细分就记（2026-12-21）
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    out["cache_write_5m"] = int(cc.get("ephemeral_5m_input_tokens") or 0)
    out["cache_write_1h"] = int(cc.get("ephemeral_1h_input_tokens") or 0)
    out["cost_usd"] = float(d.get("total_cost_usd") or 0.0)
    return out


# 取数 key 不进模型子进程（审查 2026-12-14 3.14，纵深防御）。ANTHROPIC_API_KEY 保留 —— claude 自己可能要用
_DATA_KEYS = ("FMP_API_KEY", "TIINGO_API_KEY", "FRED_API_KEY",
              "OPENAI_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY")   # 别家模型的密钥同样不给


# 提示词缓存（2026-12-21 NVDA-1221 用量记录）。订阅登录下 `claude -p` 默认 1 小时缓存，写入按普通输入的
# 2 倍计价；不联网的调用都是一次性新会话，29 次写入 161 万 token 从没读回，白付约 23%。联网调用在一次
# 会话里多轮搜索，缓存有用，但单次最长不到两分钟，5 分钟档（1.25 倍）就够。
_CACHE_FAMILY = ("DISABLE_PROMPT_CACHING", "FORCE_PROMPT_CACHING", "ENABLE_PROMPT_CACHING",
                 "CLAUDE_CODE_PROMPT_CACHE_TTL")


def _caching_off(env) -> bool:
    """用户自己关了提示词缓存 —— 材料会话读不回来，开了只会多花钱。"""
    return any(k.startswith("DISABLE_PROMPT_CACHING") and str(v).lower() not in ("", "0", "false")
               for k, v in env.items())


def _cache_env(web: bool | None, env: dict) -> dict:
    """子进程要加的缓存变量。`web`：这次调用用得上缓存（联网多轮、材料会话）→ 5 分钟档；否则关掉。用户自己设了任一同族变量就一个都不加 —— 以用户的为准。"""
    if web is None or any(k.startswith(_CACHE_FAMILY) for k in env):
        return {}
    return {"FORCE_PROMPT_CACHING_5M": "1"} if web else {"DISABLE_PROMPT_CACHING": "1"}


def _subprocess_runner(cmd: list[str], prompt: str, timeout: int, web: bool | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if k not in _DATA_KEYS}
    env.update(_cache_env(web, env))
    try:
        p = subprocess.run(cmd, input=prompt, capture_output=True,
                           text=True, timeout=timeout, env=env)
    except FileNotFoundError as e:
        raise ClaudeCliError(
            "找不到 claude 命令。请确认 Claude Code 已安装且在 PATH 中。") from e
    except subprocess.TimeoutExpired as e:
        raise ClaudeCliTimeout(f"claude 调用超时（{timeout}s）。") from e
    return p.stdout or p.stderr


def make_client(
    model: str | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    runner: Runner | None = None,
    tools: list[str] | None = None,
    retries: int = 2,
    backoff: float = 5.0,
    sleeper: Callable[[float], None] = time.sleep,
    retry_timeout: bool = False,
    log: Path | None = None,
    stage: str = "",
    share: bool = False,
):
    """返回一个 `str -> str` 的 client，可直接交给 analyst.write_body。

    prompt 走 stdin 而非 argv —— 研报 prompt 有数千字符，
    走命令行参数会撞上系统的参数长度上限。

    `tools` 默认 `None`——不开任何工具，此时命令行为与不传该参数前
    完全一致。这是有意的默认值：绝大多数调用（撰写研报正文、摘要、
    打分）是纯推理，开着工具只会让模型分心去决定要不要用、并拖慢
    响应；只有明确要联网搜索（例如 sources/web.py 的开放网络采集）
    时才该显式传 `tools=["WebSearch", "WebFetch"]` 之类的列表打开。

    `--allowedTools` 在 claude CLI 里是变长参数：如果把工具名和后面
    的提示词分别作为独立 argv 项传给它，提示词会被当成额外的工具名
    吃掉（实测报错 `Input must be provided either through stdin or
    as a prompt argument`）。所以这里把工具名用逗号拼成*一个*字符串，
    作为 `--allowedTools` 后唯一的一个 argv 元素——同时本来 prompt
    也不经过 argv（见上），双重保险不会撞上这个坑。
    """
    run = runner or functools.partial(_subprocess_runner, web=bool(tools))
    # `--tools` 管「有哪些工具」（定义进不进提示词），`--allowedTools` 管「免确认」——只给后者时
    # 内置工具的定义照样发给模型（2026-12-20 token 评估核过 `claude --help`）。不联网就全部关掉。
    # 两个都是变长参数：值作为紧跟其后的单个 argv 元素，后面接的是另一个 `--` 参数，提示词走 stdin。
    names = ",".join(tools) if tools else ""
    cmd = ["claude", "-p", "--output-format", "json", "--tools", names,
           "--setting-sources", SETTING_SOURCES,
           "--model", model or DEFAULT_MODEL, "--effort", DEFAULT_EFFORT]
    if tools:
        cmd += ["--allowedTools", names]

    lock = threading.RLock()
    share = share and not tools and not _caching_off(os.environ)
    run_cached = runner or functools.partial(_subprocess_runner, web=True)

    def record(prompt: str, raw: str, t0: float, err: Exception | None, mode: str, base: Base | None) -> None:
        if log is None:
            return
        try:
            _record(prompt, raw, t0, err, mode, base)
        except Exception as e:                      # noqa: BLE001 —— 记账失败不能打崩已付费的调用（终审 M1）
            print(f"用量记录失败（{e.__class__.__name__}: {str(e)[:80]}）", file=sys.stderr)

    def _record(prompt: str, raw: str, t0: float, err: Exception | None, mode: str, base: Base | None) -> None:
        from ir_agent import cost_log
        u = parse_usage(raw) if raw else {}
        # 分叉的提示词常以材料占位开头：角色名取第一行不是占位的
        lines = [x for x in prompt.split("\n") if x.strip() and not x.startswith("（材料")] if mode == "fork" else []
        extra = {} if mode == "full" else {
            "base": base.sid if base else _session_id(raw), "cost_raw": u.get("cost_usd", 0.0)}
        cost_log.append(Path(log), {
            "ts": datetime.now().isoformat(timespec="seconds"), "stage": stage,
            "model": model or DEFAULT_MODEL, "tools": names or "none",
            "prompt_chars": len(prompt), "prompt_sha": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16], "head": (lines[0] if lines else prompt.split("\n", 1)[0])[:60],
            "seconds": round(time.monotonic() - t0, 1),
            **{k: u.get(k, 0) for k in (*_USAGE, "cache_write_5m", "cache_write_1h")}, "cost_usd": _own_cost(u.get("cost_usd", 0.0), base),
            "mode": mode, **extra,
            "ok": err is None, "error": err.__class__.__name__ if err else ""})

    def go(prompt: str, args: list[str], call: Runner, mode: str, base: Base | None = None) -> tuple[str, str, float]:
        """一次调用（含重试），返回 (正文, CLI 原始输出, 本次花费)。"""
        for attempt in range(retries + 1):
            t0, raw = time.monotonic(), ""
            try:
                try:
                    raw = call(cmd + args, prompt, timeout)
                    text, cost = parse_result(raw)
                except ClaudeCliError as e:
                    record(prompt, raw, t0, e, mode, base)    # 失败的那次也记（此前总花费里漏算它）
                    raise
                record(prompt, raw, t0, None, mode, base)
            except ClaudeCliTimeout as e:
                # 默认不重试: 45 分钟静默等待是真代价。输出受限的调用
                # （判断项）显式开启，理由见 ClaudeCliTimeout 的 docstring。
                if not retry_timeout or attempt == retries:
                    raise
                with lock:
                    client.transient_retries += 1
                wait = backoff * (attempt + 1)
                print(f"调用超时，{wait:.0f}s 后重试"
                      f"（第 {attempt + 1}/{retries} 次）：{str(e)[:120]}",
                      file=sys.stderr)
                sleeper(wait)
                continue
            except ClaudeCliTransient as e:
                if attempt == retries:
                    raise
                with lock:
                    client.transient_retries += 1
                wait = backoff * (attempt + 1)
                # 打到 stderr —— 实跑的日志里必须留下「这一轮重连过」，
                # 否则事后分不清一份产物是一次写成的还是重试换来的。
                print(f"传输故障，{wait:.0f}s 后重试"
                      f"（第 {attempt + 1}/{retries} 次）：{str(e)[:120]}",
                      file=sys.stderr)
                sleeper(wait)
                continue
            cost = _own_cost(cost, base)
            with lock:                         # 几章同时写时共用一个客户端：累加要排队，否则会漏记
                client.total_cost_usd += cost
                client.calls += 1
            return text, raw, cost
        raise AssertionError("不可达：用尽重试的那次已经 raise 了")

    def client(prompt: str) -> str:
        return go(prompt, [], run, "full")[0]

    if share:                                  # 材料会话（`shared`）：只给不联网、没关缓存的客户端
        def open_base(text: str) -> Base:
            try:
                _, raw, cost = go(text, [], run_cached, "open")
            except NoAnswer as e:
                raise SessionGone(f"开材料会话失败：{e}") from e
            if not (sid := _session_id(raw)):
                raise SessionGone("CLI 没有返回会话编号")
            return Base(sid, cost)

        def fork(prompt: str, base: Base) -> str:
            return go(prompt, ["--resume", base.sid, "--fork-session"], run_cached, "fork", base)[0]
        client.open_base, client.fork, client.bases = open_base, fork, {}
        client.lock = lock
    client.share = share
    client.total_cost_usd = 0.0
    client.calls = 0
    # 这一轮因传输故障重连了几次。**目前只有上面那行 stderr 和测试在读
    # 它**——实跑日志里有「传输故障，5s 后重试」就够回答「这份正文是不是
    # 重试换来的」。留这个计数器是为了让调用方能把它拼进产物摘要（研报
    # 末尾的「模型开销」那一行旁边），还没接上；在接上之前不要在别处声称
    # 产物会报告重试次数。
    #
    # 顺带记一个已知的低报: 失败那次的开销，CLI 只在它自己那份错误响应
    # 里报，而 parse_result 在那条路径上是 raise 而不是 return，所以
    # total_cost_usd 不含重试掉的那次。
    # （传了 `log` 时，用量记录里有失败那次的一行，可以补算。）
    client.transient_retries = 0
    return client
