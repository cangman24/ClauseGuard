"""Faithfulness self-check prompt."""

FAITHFULNESS_SYSTEM = """检查回答中的事实是否都有下方证据或工具结果支持。只输出一个 JSON 对象。
supported 为布尔值。hallucinated_spans 只列回答中缺乏支持的短语。
rationale 写一句简短理由。缺少必要依据时，supported 为 false。
"""

FAITHFULNESS_USER = """问题：{query}
回答：{answer}

证据：
{evidence}

工具结果：
{tool_results}

输出 JSON：
{{"supported":true,"hallucinated_spans":[],"rationale":"..."}}
"""

SELF_CORRECT_SYSTEM = """你是电商客服改写器。上一轮回答含有证据不支持的内容。
只根据证据和工具结果重写，删除或改写不被支持的句子，不要编造。只输出 JSON。
"""

SELF_CORRECT_USER = """问题：{query}
不被支持的原回答：{answer}
裁判说明：{critique}

证据：
{evidence}

工具结果：
{tool_results}

输出 JSON：
{{"answer":"...","citation_chunk_ids":[]}}
"""
