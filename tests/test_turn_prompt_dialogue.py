"""对话层回归，直接检查送给模型的消息。"""
import pytest

from backend.core import turn_prompt as prompt


@pytest.mark.parametrize("text, expected", [
    ("我睡了", "简短道别"), ("晚安用英语怎么说", "直接回答"),
    ("在吗？", "牵挂"), ("晚安", "简短道别"), ("别问了", "收尾"), ("不聊了", "收尾"),
    ("睡了吗？", "直接回答"), ("换个话题", "另起"), ("好累", "认真听"),
])
def test_short_intent(text, expected):
    messages = []
    ctx = [{"role": "user", "content": text}]
    history = prompt.inject_conversation_context(messages, ctx, text, merged_msg=False)
    assert history == [] and messages == []
    assert expected in prompt.build_topic_block(text, history)


@pytest.mark.parametrize("streaming", [True, False])
def test_persona_controls_style(streaming):
    block = prompt.build_think_block(streaming=streaming)
    assert "人格卡" in block and "角色自己的习惯" in block
    assert "几乎不用" not in block and "笑死" not in block
    assert ("直接输出" in block) == streaming


async def test_memory_overlap_and_correction():
    messages = []
    prompt.inject_memory_correction(messages, "test", "你记错了，我喝茶", mock=True, ephemeral=False)
    assert "忽略与它冲突的旧摘要" in messages[0]["content"]
    recalled = [" 喜欢茶 ", "以前不喝茶", "以前不喝茶", " "]
    await prompt.inject_memory_block(messages, "test", compact_summary="以前喝咖啡",
                                     remembered=recalled, facts=["喜欢茶", "喜欢茶 "])
    block = messages[-1]["content"]
    assert block.count("喜欢茶") == block.count("以前不喝茶") == 1
    assert "以前喝咖啡" in block and "以最新说法为准" in block
    assert recalled[0] == " 喜欢茶 "


async def test_no_memory(monkeypatch):
    monkeypatch.setattr(prompt, "load_compact_summary", lambda _: None)
    messages = []
    await prompt.inject_memory_block(messages, "test", compact_summary=None,
                                     remembered=["  "], facts=[""])
    assert messages == []
