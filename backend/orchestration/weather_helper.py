# -*- coding: utf-8 -*-
"""L3 天气取数：从用户消息里抓城市，再用 wttr.in 取一句真实天气。

从 ``backend.core.pipeline`` 抽出（Phase 1 Slice 1.5a）。只服务一个场景：
用户问天气时给 ``turn_context_gather`` 一条可信的一行天气，避免「问天气不带城市」
时搜索返回全国杂乱结果、模型只能瞎猜。

失败一律返回 ``None`` / 空：天气是尽力而为的增强项，拿不到就走原来的多源求证分支。
"""
from __future__ import annotations

import re
import urllib.parse
import urllib.request

# 常见城市名 → wttr.in 查询名（中文城市直接用中文名查询即可，wttr.in 支持中文；
# 这里主要处理英文/拼音别名和易歧义名，其余城市名原样透传）
_CITY_ALIASES: dict[str, str] = {
    "北京": "Beijing", "上海": "Shanghai", "广州": "Guangzhou", "深圳": "Shenzhen",
    "武汉": "Wuhan", "襄阳": "Xiangyang", "杭州": "Hangzhou", "成都": "Chengdu",
    "重庆": "Chongqing", "西安": "Xi'an", "南京": "Nanjing", "天津": "Tianjin",
    "苏州": "Suzhou", "长沙": "Changsha", "郑州": "Zhengzhou", "青岛": "Qingdao",
    "大连": "Dalian", "厦门": "Xiamen", "昆明": "Kunming", "贵阳": "Guiyang",
    "兰州": "Lanzhou", "哈尔滨": "Harbin", "沈阳": "Shenyang", "合肥": "Hefei",
    "福州": "Fuzhou", "南昌": "Nanchang", "济南": "Jinan", "石家庄": "Shijiazhuang",
    "太原": "Taiyuan", "呼和浩特": "Hohhot", "南宁": "Nanning", "海口": "Haikou",
    "银川": "Yinchuan", "西宁": "Xining", "乌鲁木齐": "Urumqi", "拉萨": "Lhasa",
    "香港": "Hong Kong", "澳门": "Macau", "台北": "Taipei", "高雄": "Kaohsiung",
}


def _extract_city(text: str) -> str | None:
    """从用户消息里提取城市名（用于天气查询）。

    规则：优先用已知城市别名表匹配（覆盖国内主要城市，可靠且不会误抓动词），
    命中直接返回；未命中时再用「城市名紧贴天气词」的正则兜底（覆盖港澳台/国外等
    不在表里的城市）。返回 None 表示没提到城市，调用方应回落到 mood_city。
    """
    # 1) 已知城市别名表优先（含中文名，避免「查一下上海」把动词一起吸进去）
    for name in _CITY_ALIASES:
        if name in text:
            return name
    # 2) 正则兜底：中文城市 2~6 字 + 天气词（覆盖表外城市）
    m = re.search(r"([\u4e00-\u9fa5]{2,6}?)的?(?:今天|明天|现在)?(?:天气|气温|温度|多少度|下雨|下雪|晴|阴)", text)
    if m:
        city = m.group(1).strip()
        # 剥离常见动词/虚词前缀，避免「我想知道巴黎天气」误抓成「我想知道巴黎」
        for prefix in ("我想知道", "我想查", "请问", "帮我查", "查一下", "查", "一下", "帮我", "请", "今天", "明天", "现在", "这", "那"):
            if city.startswith(prefix):
                city = city[len(prefix):]
        city = city.strip()
        if city and len(city) >= 2:
            return city
    return None


def _fetch_weather(city: str) -> str | None:
    """返回如「襄阳：晴 30°C 微风」的天气描述；失败返回 None。"""
    try:
        query = _CITY_ALIASES.get(city, city)
        url = f"https://wttr.in/{urllib.parse.quote(query)}?format=4&lang=zh"
        # 与 web_fetch 同一 SSRF 防线：出网前统一过 check_url（公网 http(s) 校验）
        from ..tools.safety import check_url

        ok_url, _ = check_url(url)
        if not ok_url:
            return None
        req = urllib.request.Request(url, headers={"User-Agent": "curl/7.68"})
        # 说明：这里不像 web_fetch 那样做逐跳重定向复检——wttr.in 为固定公共
        # 域名、city 参数已 urlencode、返回仅用于展示天气；未知城市返回的是
        # 文本 "Unknown location" 而非重定向，无内网可达面，风险可接受。
        with urllib.request.urlopen(req, timeout=8) as resp:
            line = resp.read().decode("utf-8", "ignore")
        line = line.strip()
        if not line or line.startswith("Unknown"):
            return None
        return line
    except Exception:
        return None


__all__ = ["_extract_city", "_fetch_weather", "_CITY_ALIASES"]
