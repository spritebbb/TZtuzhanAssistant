"""通用 LLM JSON 解析工具。

从 core/daily.py 抽出：解析模型返回的 JSON，容忍 ```json 围栏与前置标记，
内容被 max_tokens 截断时尽力补全未闭合的引号/数组/对象。

⚠️ 不要和另外两处合并：
- core/perception.py 的 _parse_json 用正则取首个 {...} 并追加 ast.literal_eval
  兜底（处理模型输出单引号键），失败返回 None；tests/test_perception_parse.py
  锁定了这些行为。
- core/profile.py 的 _parse_json 故意在解析失败时抛异常，供调用方的 except
  "不推进游标"重试，改成返回空 dict 会把失败当成功、永久丢数据。
"""
import json

__all__ = ["parse_llm_json", "repair_truncated_json"]


def parse_llm_json(resp: str, repair=None) -> dict:
    """解析 LLM 返回的 JSON，容忍常见噪声；截断时尽力补全。失败返回空 dict。

    repair: 可选的截断修复函数，默认用本模块的 repair_truncated_json。
    调用方若需要保留自身命名空间下的 patch 语义，可显式传入（见 daily._parse_json）。
    """
    text = resp.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    if text.startswith("json"):
        text = text[4:].strip()
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        pass
    # 截断修复：LLM（尤其推理模型）可能因 max_tokens 被切断，
    # 尝试补全未闭合的引号/数组/对象后再解析。
    repaired = (repair or repair_truncated_json)(text)
    if repaired is not None:
        return repaired
    return {}


def repair_truncated_json(text: str) -> dict | None:
    """尽力修复被截断的 JSON（补全引号/方括号/花括号），失败返回 None。"""
    t = text
    try:
        data = json.loads(t)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    candidates = []
    # 字符串值被切断（引号数成奇数）：补闭合引号，并连同括号一起闭合
    if t.count('"') % 2 == 1:
        candidates.append(t + '"')
        candidates.append(t + '"]}')
        candidates.append(t + '"]')
        candidates.append(t + '"}')
    for extra in ("]}", "}]", "]", "}"):
        candidates.append(t + extra)
    seen = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        try:
            data = json.loads(cand)
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            continue
    return None
