"""记录证据关系，计算跨版本影响范围，并导出可独立查看的图。"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict, deque
from copy import deepcopy
from html import escape


GRAPH_VERSION = "1.0"
NODE_KINDS = ("Source", "Evidence", "Finding", "Claim", "Paragraph", "Audit")
EDGE_KINDS = {"supports", "contradicts", "derived_from", "references", "depends_on"}
EDGE_COLORS = {"supports": "#17634e", "contradicts": "#b53c3c", "derived_from": "#7b57a6",
               "references": "#216f97", "depends_on": "#64748b"}


def fingerprint(value: object) -> str:
    """对规范 UTF-8 JSON 计算 SHA-256，字段顺序不会改变指纹。"""
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def make_graph(nodes: list[dict], edges: list[dict]) -> dict:
    """校验节点与关系，返回顺序稳定且可序列化的独立图快照。"""
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ValueError("图的节点和关系必须是列表")
    node_ids = set()
    for node in nodes:
        if not isinstance(node, dict) or set(node) != {"id", "kind", "fingerprint", "data"}:
            raise ValueError("节点必须包含 id、kind、fingerprint 和 data")
        identifier = node["id"]
        if not isinstance(identifier, str) or not identifier.strip() or identifier in node_ids:
            raise ValueError("节点 id 必须是非空且唯一的字符串")
        if node["kind"] not in NODE_KINDS:
            raise ValueError(f"未知节点类型：{node['kind']}")
        digest = node["fingerprint"]
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError(f"节点指纹必须是小写 SHA-256 十六进制值：{identifier}")
        if not isinstance(node["data"], dict):
            raise ValueError(f"节点 data 必须是对象：{identifier}")
        node_ids.add(identifier)
    edge_keys = set()
    for edge in edges:
        if not isinstance(edge, dict) or set(edge) != {"source", "target", "kind"}:
            raise ValueError("关系必须包含 source、target 和 kind")
        source, target, kind = edge["source"], edge["target"], edge["kind"]
        if not isinstance(kind, str) or kind not in EDGE_KINDS:
            raise ValueError(f"未知关系类型：{kind}")
        if any(not isinstance(endpoint, str) or endpoint not in node_ids for endpoint in (source, target)):
            raise ValueError(f"关系端点必须引用实际图节点：{source} → {target}")
        key = (source, target, kind)
        if key in edge_keys:
            raise ValueError(f"图含重复关系：{source} → {target} ({kind})")
        edge_keys.add(key)
    graph = {"contract_version": GRAPH_VERSION,
             "nodes": sorted(nodes, key=lambda node: (NODE_KINDS.index(node["kind"]), node["id"])),
             "edges": sorted(edges, key=_edge_key)}
    # 预先验证节点附带数据，避免入库后才因无法输出 JSON 而失败。
    fingerprint(graph)
    return deepcopy(graph)


def _edge_key(edge: dict) -> tuple[str, str, str]:
    """用包含关系类型的三元组比较边，保留同一对节点的不同关系。"""
    return edge["source"], edge["target"], edge["kind"]


def _validated_graph(graph: dict) -> dict:
    """将外部读入的图所使用的契约和全部引用一起校验。"""
    if not isinstance(graph, dict) or graph.get("contract_version") != GRAPH_VERSION:
        raise ValueError(f"证据图 contract_version 必须是 {GRAPH_VERSION}")
    return make_graph(graph.get("nodes"), graph.get("edges"))


def impact(old_graph: dict, new_graph: dict) -> dict:
    """按节点指纹和关系差异求影响闭包，复用两版共有且无变化依赖的节点。"""
    old_graph, new_graph = _validated_graph(old_graph), _validated_graph(new_graph)
    before = {node["id"]: (node["kind"], node["fingerprint"]) for node in old_graph["nodes"]}
    after = {node["id"]: (node["kind"], node["fingerprint"]) for node in new_graph["nodes"]}
    direct = {node_id for node_id in before.keys() | after.keys() if before.get(node_id) != after.get(node_id)}
    old_edges = {_edge_key(edge) for edge in old_graph["edges"]}
    new_edges = {_edge_key(edge) for edge in new_graph["edges"]}
    # 关系从源节点发出，增删边先改变其源节点。已删除的依赖仍可能影响旧版的消费者。
    direct.update(source for source, _, _ in old_edges ^ new_edges)
    consumers = defaultdict(set)
    for source, target, kind in old_edges | new_edges:
        if kind == "depends_on":
            consumers[target].add(source)
    affected = set(direct)
    pending = deque(direct)
    while pending:
        changed = pending.popleft()
        newly_affected = consumers[changed] - affected
        affected.update(newly_affected)
        pending.extend(newly_affected)
    return {"direct": sorted(direct), "indirect": sorted(affected - direct),
            "reusable": sorted((before.keys() & after.keys()) - affected)}


def _label(node: dict) -> str:
    """优先显示标签，再尝试摘要、来源名、位置或已提交的文字。"""
    for field in ("label", "name", "location", "statement", "text", "quote", "reason", "preview"):
        value = node["data"].get(field)
        if isinstance(value, str) and value.strip():
            return value
    return node["id"]


def _clean_label(value: str) -> str:
    """移除控制字符并将换行折叠为空格，使文字可以安全嵌入图。"""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]+", " ", value)


def _dot_label(value: str) -> str:
    """转义 DOT 字符串，防止标签被解析成 Graphviz 控制指令。"""
    return _clean_label(value).replace("\\", "\\\\").replace('"', '\\"')


def _render_dot(graph: dict) -> str:
    """用程序生成的 ASCII 节点名导出 Graphviz DOT。"""
    identifiers = {node["id"]: f"n{index}" for index, node in enumerate(graph["nodes"])}
    lines = ["digraph evidence {", "  rankdir=LR;", "  node [shape=box];"]
    for node in graph["nodes"]:
        identifier = identifiers[node["id"]]
        label = _dot_label(f"{node['kind']} | {_label(node)}")
        tooltip = _dot_label(node["id"])
        lines.append(f'  {identifier} [label="{label}", tooltip="{tooltip}"];')
    for edge in graph["edges"]:
        source, target, kind = _edge_key(edge)
        lines.append(f'  {identifiers[source]} -> {identifiers[target]} [label="{kind}", color="{EDGE_COLORS[kind]}"];')
    lines.append("}")
    return "\n".join(lines) + "\n"


def _render_svg(graph: dict) -> str:
    """按节点类型分列渲染静态 SVG，无脚本或外部资源。"""
    grouped = {kind: [node for node in graph["nodes"] if node["kind"] == kind] for kind in NODE_KINDS}
    columns = [kind for kind, nodes in grouped.items() if nodes]
    column_width, box_width, box_height, row_height = 224, 176, 49, 76
    width = max(740, 24 + column_width * len(columns))
    height = 112 + row_height * max((len(nodes) for nodes in grouped.values()), default=1)
    positions = {node["id"]: (24 + column * column_width, 88 + row * row_height)
                 for column, kind in enumerate(columns) for row, node in enumerate(grouped[kind])}
    lines = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img">',
             "<title>证据依赖图</title>", "<defs>"]
    for kind, color in EDGE_COLORS.items():
        lines.append(f'<marker id="arrow-{kind}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
                     f'markerHeight="7" orient="auto"><path d="M0 0 L10 5 L0 10 Z" fill="{color}"/></marker>')
    lines.extend(["</defs>", f'<rect width="{width}" height="{height}" fill="#f8fafc"/>',
                  '<g font-family="sans-serif" font-size="13">'])
    for column, (kind, color) in enumerate(EDGE_COLORS.items()):
        x = 24 + column * 140
        dash = ' stroke-dasharray="5 4"' if kind == "depends_on" else ""
        lines.extend([f'<line x1="{x}" x2="{x+23}" y1="26" y2="26" stroke="{color}"{dash}/>',
                      f'<text x="{x+28}" y="30" font-size="12" fill="#334155">{kind}</text>'])
    for edge in graph["edges"]:
        source, target, kind = _edge_key(edge)
        sx, sy = positions[source]
        tx, ty = positions[target]
        left_to_right = sx < tx
        start_x = sx + box_width if left_to_right or sx == tx else sx
        end_x = tx if left_to_right else tx + box_width
        turn_x = max(start_x, end_x) + 20 if sx == tx else (start_x + end_x) // 2
        start_y, end_y = sy + box_height // 2, ty + box_height // 2
        if source == target:
            end_y += 12
        dash = ' stroke-dasharray="5 4"' if kind == "depends_on" else ""
        lines.append(f'<path d="M{start_x} {start_y} H{turn_x} V{end_y} H{end_x}" fill="none" '
                     f'stroke="{EDGE_COLORS[kind]}"{dash} marker-end="url(#arrow-{kind})">'
                     f'<title>{kind}: {escape(_clean_label(source))} → {escape(_clean_label(target))}</title></path>')
    for column, kind in enumerate(columns):
        x = 24 + column * column_width
        lines.append(f'<text x="{x}" y="68" font-size="15" font-weight="bold" fill="#0f172a">{kind}</text>')
        for node in grouped[kind]:
            x, y = positions[node["id"]]
            identifier = _clean_label(node["id"])
            label = _clean_label(_label(node))
            short_id = identifier[:23] + "…" if len(identifier) > 23 else identifier
            short_label = label[:15] + "…" if len(label) > 15 else label
            lines.extend([f'<g><title>{escape(identifier)} | {escape(label)}</title>',
                          f'<rect x="{x}" y="{y}" width="{box_width}" height="{box_height}" rx="6" '
                          'fill="#ffffff" stroke="#b8c5d4"/>',
                          f'<text x="{x+9}" y="{y+19}" fill="#0f172a">{escape(short_label)}</text>',
                          f'<text x="{x+9}" y="{y+36}" font-size="10" fill="#475569">'
                          f'{escape(short_id)}</text></g>'])
    lines.append("</g></svg>")
    return "\n".join(lines) + "\n"


def render(graph: dict, format: str = "json") -> str:
    """导出 UTF-8 文本，调用方决定写文件、显示或直接交给其他程序。"""
    graph = _validated_graph(graph)
    if format == "json":
        return json.dumps(graph, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True) + "\n"
    if format == "dot":
        return _render_dot(graph)
    if format == "svg":
        return _render_svg(graph)
    raise ValueError("图导出格式必须是 json、dot 或 svg")
