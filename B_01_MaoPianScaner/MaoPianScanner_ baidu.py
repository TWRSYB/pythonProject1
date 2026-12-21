#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按名称规则对指定目录下的子项进行分类归档
=======================================

功能
----
1. 扫描 --scan-dir 下的**直接子项**（子文件夹 / 子文件，不递归）；
2. 用子项的**名称**去匹配下方「分类规则表」中的规则（所有字母不区分大小写）；
3. 命中恰好 1 条规则 → 移动到该规则对应的归档目录（<归档根>/<规则代号>）；
4. 命中 2 条及以上   → 移动到「_待人工_多命中」目录，等人工分类；
5. 命中 0 条规则     → 移动到「_待人工_未命中」目录，等人工分类；
6. 目标目录里已经有同名项 → 移动到「_待人工_目标同名」目录，等人工处理；
7. 每次运行都会输出一份 CSV 核对表（utf-8-sig 编码，Excel 可直接双击打开）。

安全开关（重要）
----------------
默认是**预演（dry-run）模式**：只扫描、只生成 CSV，不移动任何东西。
确认核对表没问题后，加上 --apply 参数才会真正移动文件。

常用命令
--------
    python organize_by_name.py --selftest                                  # 跑内置规则自检用例
    python organize_by_name.py --scan-dir "D:/待整理"                        # 预演（默认，不动文件）
    python organize_by_name.py --scan-dir "D:/待整理" --apply                # 真正执行移动
    python organize_by_name.py --scan-dir "D:/待整理" --archive-dir "D:/归档" --apply

维护提示
--------
所有规则集中在下方 RULES 列表中，每条规则都用中文注释写明了业务含义与示例；
新增 / 修改规则时，只需在 RULES 里增删条目，并在 SELFTEST_CASES 中补充用例即可。
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

# =============================================================================
# 一、默认配置（都可以被命令行参数覆盖）
# =============================================================================

# 默认扫描目录（仅在未传 --scan-dir 时使用）
DEFAULT_SCAN_DIR = Path("inbox")

# 归档相关目录名
ARCHIVE_DIR_NAME = "_归档"                 # 归档根目录（默认放在扫描目录下）
MANUAL_MULTI_NAME = "_待人工_多命中"         # 命中多条规则，待人工分类
MANUAL_UNMATCHED_NAME = "_待人工_未命中"     # 没有命中任何规则，待人工分类
MANUAL_CONFLICT_NAME = "_待人工_目标同名"    # 目标目录已有同名项，待人工处理

# CSV 核对表的默认输出目录与文件名前缀
RESULT_CSV_DIR = Path("result")
RESULT_CSV_PREFIX = "分类归档核对表_"

# 正则统一匹配标志：
#   re.IGNORECASE —— 所有字母不区分大小写（需求 7）
#   re.ASCII      —— 让 \d 只认半角数字 0-9，避免全角字符（如“１２３”）被误当成数字
REGEX_FLAGS = re.IGNORECASE | re.ASCII


# =============================================================================
# 二、通用校验函数
# =============================================================================

# ddMMyy 日期：连续的 6 位半角数字，且前后都不能再紧邻数字（保证“恰好 6 位”）
_DDMMYY_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)", REGEX_FLAGS)


def _is_valid_ddmmyy(s: str) -> bool:
    """判断 6 位字符串是否为一个合法的 ddMMyy 日期（日在前、月在中、年在后）。

    例：101225 -> 2025-12-10（合法）；320225 -> 32 日（非法）；131325 -> 13 月（非法）。
    """
    day, month, y2 = int(s[0:2]), int(s[2:4]), int(s[4:6])
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        return False
    try:
        date(2000 + y2, month, day)
        return True
    except ValueError:
        pass
    # 兼容 20 世纪的历史资料（如 991225 -> 1999-12-25）
    try:
        date(1900 + y2, month, day)
        return True
    except ValueError:
        return False


def has_valid_ddmmyy(name: str) -> bool:
    """名称中是否至少含有一个合法的 ddMMyy 日期。"""
    return any(_is_valid_ddmmyy(m.group(1)) for m in _DDMMYY_RE.finditer(name))


# n 空 规则用的解析：数字（无前导 0）+ 空白 + 其他内容
_N_SPACE_RE = re.compile(r"(0|[1-9]\d*)\s+(.+)")


def is_n_space_folder(name: str, limit: int = 30) -> bool:
    """n 空：名称以数字开头 + 空格 + 其他字符串；数字无前导 0，且数值不得大于 limit。

    例：12 客户资料 ✓、0 临时 ✓、30 上限 ✓、31 超限 ✗、01 前导零 ✗。
    """
    m = _N_SPACE_RE.match(name)
    return bool(m) and int(m.group(1)) <= limit


# =============================================================================
# 三、分类规则表
# =============================================================================
#
# 每条规则的字段：
#   key         —— 分类代号，同时作为归档子目录名：<归档根>/<key>
#   comment     —— 业务含义（给后续开发人员阅读，可与需求条目一一对应）
#   regexes     —— 正则列表；名称命中其中任意一条即算“名称匹配”
#   folder_only —— True 表示该规则只对文件夹生效（对文件不适用）
#   extra       —— 可选的附加校验函数；与 regexes 同时成立才算命中
#   target      —— 归档子目录名，留空时取 key
#
# 两条全局约定：
#   * 所有字母不区分大小写（REGEX_FLAGS = IGNORECASE | ASCII）；
#   * 「恰好跟着 N 位数字」用 (?!\d) 收尾，表示这串数字的位数刚好是 N 位。
#     例如 EMM-45 命中「EMM-nn」，而 EMM-456 有 3 位数字、不命中「EMM-nn」。
#     若某天业务上希望放宽（只要出现过 N 位数字就算命中），把 (?!\d) 去掉即可。
#   * 匹配的是子项的“名称”（不含路径）。
#
# 添加新规则：复制一条 Rule(...) 即可，归档目录会自动按 key 建立。


@dataclass(frozen=True)
class Rule:
    key: str                                    # 分类代号（同时作为归档子目录名）
    comment: str                                # 业务含义说明
    regexes: Sequence[str]                      # 名称匹配用正则（任一命中即可）
    extra: Optional[Callable[[str], bool]] = None   # 附加校验（如日期合法性）
    folder_only: bool = False                   # 是否仅对文件夹生效
    target: str = ""                            # 归档子目录名，留空取 key

    @property
    def dir_name(self) -> str:
        return self.target or self.key


RULES: List[Rule] = [

    # ---------- (1) 2Boneo ----------
    # 名称中包含「2Boneo」「2Bon」「二版」中的任意一个，
    # 并且（同时）包含一个 ddMMyy 格式的合法日期（各 2 位的日 / 月 / 年，如 101225 = 2025-12-10）。
    # 说明：2Boneo 本身已包含 2Bon，两个关键字并列只是与业务描述一一对应。
    Rule(
        key="2Boneo",
        comment="含 2Boneo / 2Bon / 二版，且含合法 ddMMyy 日期",
        regexes=[r"2BONEO", r"2BON", r"二版"],
        extra=has_valid_ddmmyy,
    ),

    # ---------- (2) DDRP-nn ----------
    # 名称中包含「DDRP-」或「DDRPBD-」，其后恰好跟着 2 位数字。
    # 例：DDRP-12 ✓；DDRPBD-07 ✓；DDRP-123 ✗（数字有 3 位）。
    Rule(
        key="DDRP-nn",
        comment="含 DDRP- 或 DDRPBD-，后接恰好 2 位数字",
        regexes=[r"(?:DDRPBD-|DDRP-)\d{2}(?!\d)"],
    ),

    # ---------- (3) EMM-nnn ----------
    # 名称中包含「EMM-」，其后恰好跟着 3 位数字。例：EMM-123 ✓；EMM-12 ✗。
    Rule(
        key="EMM-nnn",
        comment="含 EMM-，后接恰好 3 位数字",
        regexes=[r"EMM-\d{3}(?!\d)"],
    ),

    # ---------- (4) EMMnn ----------
    # 名称中包含「EMM」，其后恰好跟着 2 位数字。例：EMM45 ✓；EMM-45 ✗；EMM456 ✗。
    Rule(
        key="EMMnn",
        comment="含 EMM，后接恰好 2 位数字",
        regexes=[r"EMM\d{2}(?!\d)"],
    ),

    # ---------- (5) GDDnnnn ----------
    # 名称中包含「GDD」或「GDD-」，其后恰好跟着 4 位数字。例：GDD1234 ✓、GDD-5678 ✓、GDD123 ✗。
    Rule(
        key="GDDnnnn",
        comment="含 GDD 或 GDD-，后接恰好 4 位数字",
        regexes=[r"GDD-?\d{4}(?!\d)"],
    ),

    # ---------- (6) IEK-nnn ----------
    # 名称中包含「IEK-」，其后恰好跟着 3 位数字。
    Rule(
        key="IEK-nnn",
        comment="含 IEK-，后接恰好 3 位数字",
        regexes=[r"IEK-\d{3}(?!\d)"],
    ),

    # ---------- (7) ibnnnn ----------
    # 名称中包含「ib」（不区分大小写），其后恰好跟着 4 位数字。例：ib1234 ✓、IB12345 ✗。
    Rule(
        key="ibnnnn",
        comment="含 ib，后接恰好 4 位数字",
        regexes=[r"IB\d{4}(?!\d)"],
    ),

    # ---------- (8) ML-nnn ----------
    # 名称中包含「ML-」，其后恰好跟着 3 位数字。
    Rule(
        key="ML-nnn",
        comment="含 ML-，后接恰好 3 位数字",
        regexes=[r"ML-\d{3}(?!\d)"],
    ),

    # ---------- (9) NG-nnn ----------
    # 名称中包含「NG-」，其后恰好跟着 3 位数字。
    Rule(
        key="NG-nnn",
        comment="含 NG-，后接恰好 3 位数字",
        regexes=[r"NG-\d{3}(?!\d)"],
    ),

    # ---------- (10) NX-nn ----------
    # 名称中包含「NX-」，其后恰好跟着 2 位数字；但前面紧邻 C 的「CNX-」不算（由下一条规则负责）。
    # (?<!C) 为负向后顾断言：NX- 前面紧邻的字符不能是 C。例：NX-12 ✓、ANX-34 ✓、CNX-56 ✗。
    Rule(
        key="NX-nn",
        comment="含 NX-（前面不能紧邻 C），后接恰好 2 位数字",
        regexes=[r"(?<!C)NX-\d{2}(?!\d)"],
    ),

    # ---------- (11) CNX-nn ----------
    # 名称中包含「CNX-」，其后恰好跟着 2 位数字。
    Rule(
        key="CNX-nn",
        comment="含 CNX-，后接恰好 2 位数字",
        regexes=[r"CNX-\d{2}(?!\d)"],
    ),

    # ---------- (12) NXX-nn ----------
    # 名称中包含「NXX-」，其后恰好跟着 2 位数字。
    Rule(
        key="NXX-nn",
        comment="含 NXX-，后接恰好 2 位数字",
        regexes=[r"NXX-\d{2}(?!\d)"],
    ),

    # ---------- (13) PPMnnn ----------
    # 名称中包含「PPM」或「PPM-」，其后恰好跟着 3 位数字。例：PPM123 ✓、PPM-456 ✓。
    Rule(
        key="PPMnnn",
        comment="含 PPM 或 PPM-，后接恰好 3 位数字",
        regexes=[r"PPM-?\d{3}(?!\d)"],
    ),

    # ---------- (14) SED-nnn ----------
    # 名称中包含「SED」或「SED-」，其后恰好跟着 3 位数字。例：SED789 ✓、SED-789 ✓。
    Rule(
        key="SED-nnn",
        comment="含 SED 或 SED-，后接恰好 3 位数字",
        regexes=[r"SED-?\d{3}(?!\d)"],
    ),

    # ---------- (15) TMDV-nn ----------
    # 名称中包含「TMDV-」，其后恰好跟着 2 位数字。
    Rule(
        key="TMDV-nn",
        comment="含 TMDV-，后接恰好 2 位数字",
        regexes=[r"TMDV-\d{2}(?!\d)"],
    ),

    # ---------- (15) TSDV-nn（需求编号与上一条重复，此处按独立规则处理）----------
    # 名称中包含「TSDV-」，其后恰好跟着 2 位数字。
    Rule(
        key="TSDV-nn",
        comment="含 TSDV-，后接恰好 2 位数字",
        regexes=[r"TSDV-\d{2}(?!\d)"],
    ),

    # ---------- (16) SSDV-nn ----------
    # 名称中包含「SSDV-」，其后恰好跟着 2~3 位数字。例：SSDV-14 ✓、SSDV-145 ✓、SSDV-1456 ✗。
    Rule(
        key="SSDV-nn",
        comment="含 SSDV-，后接恰好 2~3 位数字",
        regexes=[r"SSDV-\d{2,3}(?!\d)"],
    ),

    # ---------- (17) uh201-nnn-nnnnnn ----------
    # 名称中包含「uh201-」，其后恰好 3 位数字，再紧跟「-」，再恰好 6 位数字。
    # 例：uh201-123-456789 ✓；uh201-123-4567890 ✗（末段 7 位）。
    Rule(
        key="uh201-nnn-nnnnnn",
        comment="含 uh201-，后接恰好 3 位数字、-、恰好 6 位数字",
        regexes=[r"UH201-\d{3}-\d{6}(?!\d)"],
    ),

    # ---------- (18) n空 ----------
    # 只对文件夹生效：名称以数字开头、紧跟空格，之后是其他字符串；
    # 数字不能有前导 0，且数值不得大于 30。例：12 客户资料 ✓、0 临时 ✓、31 超限 ✗、01 前导零 ✗。
    Rule(
        key="n空",
        comment="（仅文件夹）数字（无前导 0、≤30）+ 空格 + 其他字符串",
        regexes=[r"^\d+\s+"],
        extra=is_n_space_folder,
        folder_only=True,
    ),

    # ---------- (19) nnn- ----------
    # 只对文件夹生效：名称以 3 位数字 +「-」开头，后面跟着其他字符串。
    # 例：123-订单 ✓；1234-订单 ✗（第 4 位不是 -）。
    Rule(
        key="nnn-",
        comment="（仅文件夹）名称以 3 位数字 + - 开头",
        regexes=[r"^\d{3}-"],
        folder_only=True,
    ),

    # ---------- (20) nnnn- ----------
    # 只对文件夹生效：名称以 4 位数字 +「-」开头，后面跟着其他字符串。
    # 例：1234-订单 ✓；12345-订单 ✗。
    Rule(
        key="nnnn-",
        comment="（仅文件夹）名称以 4 位数字 + - 开头",
        regexes=[r"^\d{4}-"],
        folder_only=True,
    ),

    # ---------- (21) DM ----------
    # 名称以「HAC」或「HAT」开头，其后恰好跟着 4~5 位数字。
    # 例：HAC1234 ✓、HAT12345 ✓、HAC123 ✗、HAC123456 ✗（6 位）。
    Rule(
        key="DM",
        comment="以 HAC / HAT 开头，后接恰好 4~5 位数字",
        regexes=[r"^HA[CT]\d{4,5}(?!\d)"],
    ),

    # ---------- (22) DZnnn ----------
    # 名称中包含「DZ」，其后恰好跟着 3 位数字。
    Rule(
        key="DZnnn",
        comment="含 DZ，后接恰好 3 位数字",
        regexes=[r"DZ\d{3}(?!\d)"],
    ),

    # ---------- (23) DZ-nnn ----------
    # 名称中包含「DZ-」，其后恰好跟着 3 位数字。
    Rule(
        key="DZ-nnn",
        comment="含 DZ-，后接恰好 3 位数字",
        regexes=[r"DZ-\d{3}(?!\d)"],
    ),
]

# 预编译正则，提高匹配效率
MATCHERS: Dict[str, List[re.Pattern]] = {
    rule.key: [re.compile(p, REGEX_FLAGS) for p in rule.regexes] for rule in RULES
}


def matched_rules(name: str, is_dir: bool) -> List[Rule]:
    """返回某个子项名称命中的全部规则（可能 0 条、1 条或多条）。"""
    hits: List[Rule] = []
    for rule in RULES:
        if rule.folder_only and not is_dir:
            continue
        if not any(p.search(name) for p in MATCHERS[rule.key]):
            continue
        if rule.extra is not None and not rule.extra(name):
            continue
        hits.append(rule)
    return hits


# =============================================================================
# 四、路径 / 移动 工具
# =============================================================================

def unique_path(path: Path) -> Path:
    """目标路径已存在时，自动追加 _1、_2 …… 直到不冲突（避免覆盖同名项）。"""
    if not path.exists():
        return path
    if path.is_dir():
        stem, suffix = path.name, ""
    else:
        stem, suffix = path.stem, path.suffix
    for i in range(1, 1000):
        candidate = path.with_name(f"{stem}_{i}{suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"无法为 {path} 生成不冲突的目标路径")


# =============================================================================
# 五、主流程
# =============================================================================

@dataclass
class Row:
    """CSV 核对表中的一行。"""
    index: int          # 序号
    name: str           # 子项名称
    kind: str           # 文件 / 文件夹
    hit_rules: str      # 命中的规则代号（多个用 | 分隔）
    hit_count: int      # 命中规则数
    decision: str       # 判定：唯一命中 / 多命中·待人工 / 未命中·待人工
    route: str          # 去向：归档 / 多命中·待人工 / 未命中·待人工 / 目标同名·待人工
    target_dir: str     # 目标目录
    final_path: str     # 最终落点（含自动改名后的完整路径）
    moved: str          # 是否已移动
    note: str           # 备注


@dataclass
class Config:
    """一次运行的全部配置。"""
    scan_dir: Path
    archive_root: Path
    multi_dir: Path
    unmatched_dir: Path
    conflict_dir: Path
    csv_path: Path
    apply: bool


CSV_HEADER = ["序号", "子项名称", "类型", "命中规则", "命中规则数", "判定",
              "去向", "目标目录", "最终落点", "是否已移动", "备注"]


def collect_items(scan_dir: Path, excluded: Set[Path]) -> List[Tuple[Path, bool]]:
    """列出扫描目录下的直接子项；排除程序自己的归档目录 / 结果目录。"""
    items: List[Tuple[Path, bool]] = []
    with os.scandir(scan_dir) as it:
        for entry in it:
            path = Path(entry.path)
            try:
                if path.resolve() in excluded:
                    continue
            except OSError:
                pass
            items.append((path, entry.is_dir(follow_symlinks=False)))
    items.sort(key=lambda item: os.path.normcase(item[0].name))
    return items


def run(cfg: Config) -> List[Row]:
    """执行一次扫描 + 分类归档，返回核对表数据。"""
    if not cfg.scan_dir.is_dir():
        raise SystemExit(f"[错误] 扫描目录不存在或不是目录：{cfg.scan_dir}")

    # 程序自己的目录不能被当成待分类的子项
    excluded = {
        p.resolve()
        for p in (cfg.archive_root, cfg.multi_dir, cfg.unmatched_dir,
                  cfg.conflict_dir, cfg.csv_path.parent)
    }

    items = collect_items(cfg.scan_dir, excluded)

    print("[信息] 扫描目录  ：", cfg.scan_dir)
    print("[信息] 归档根目录：", cfg.archive_root)
    print("[信息] 运行模式  ：",
          "真实执行（会移动子项）" if cfg.apply else "预演（只生成核对表，不移动任何子项）")
    print("[信息] 待处理子项：", len(items), "个")
    print()

    rows: List[Row] = []

    for index, (path, is_dir) in enumerate(items, start=1):
        name = path.name
        kind = "文件夹" if is_dir else "文件"
        hits = matched_rules(name, is_dir)
        notes: List[str] = []

        # ---- 判定去向 ----
        if len(hits) == 0:
            decision = "未命中·待人工"
            route = "未命中·待人工"
            target_dir = cfg.unmatched_dir
        elif len(hits) == 1:
            decision = "唯一命中"
            route = "归档"
            target_dir = cfg.archive_root / hits[0].dir_name
        else:
            decision = "多命中·待人工"
            route = "多命中·待人工"
            target_dir = cfg.multi_dir

        # ---- 目标同名检查（需求 10）----
        final = target_dir / name
        if final.exists():
            notes.append(f"目标目录已有同名项：{target_dir}")
            route = "目标同名·待人工"
            target_dir = cfg.conflict_dir
            final = unique_path(cfg.conflict_dir / name)

        # ---- 移动（预演模式下不动文件）----
        moved = "否（预演）"
        if cfg.apply:
            final.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(final))
            moved = "是"
            notes.append(f"已移动：{path} -> {final}")

        rows.append(Row(
            index=index, name=name, kind=kind,
            hit_rules="|".join(h.key for h in hits), hit_count=len(hits),
            decision=decision, route=route, target_dir=str(target_dir),
            final_path=str(final), moved=moved, note="；".join(notes),
        ))

        print(f"  {index:>3}. {name}  [{kind}]  {decision}  ->  {final}")

    return rows


def write_csv(csv_path: Path, rows: List[Row]) -> None:
    """把核对表写成 CSV（utf-8-sig，Excel 可直接打开）。"""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(CSV_HEADER)
        for row in rows:
            writer.writerow([
                row.index, row.name, row.kind, row.hit_rules, row.hit_count,
                row.decision, row.route, row.target_dir, row.final_path,
                row.moved, row.note,
            ])


def print_total(cfg: Config, rows: List[Row]) -> None:
    """打印汇总信息。"""
    print()
    print("=" * 72)
    print(f"共处理 {len(rows)} 个子项：")
    for route, count in Counter(row.route for row in rows).items():
        print(f"    {route}：{count}")
    print()
    print("归档根目录：", cfg.archive_root)
    print("核对表 CSV：", cfg.csv_path)
    if not cfg.apply:
        print("提示：当前为预演模式，未移动任何文件；确认核对表无误后，加 --apply 再执行。")


# =============================================================================
# 六、规则自检
# =============================================================================
# 用例格式：(子项名称, 是否文件夹, 期望命中的规则代号集合)

SELFTEST_CASES: List[Tuple[str, bool, Set[str]]] = [

    # ---------- (1) 2Boneo ----------
    ("2Boneo_101225.zip", False, {"2Boneo"}),
    ("2Bon_311225.rar", False, {"2Boneo"}),
    ("二版 010126.doc", False, {"2Boneo"}),
    ("2Boneo_320225.txt", False, set()),        # 32 日：非法日期
    ("2Boneo_131325.txt", False, set()),        # 13 月：非法日期
    ("2Boneo_290226.txt", False, set()),        # 2026 年 2 月没有 29 日
    ("2Boneo_20251210.txt", False, set()),      # 8 位 yyyyMMdd，不是 6 位 ddMMyy

    # ---------- (2) DDRP-nn ----------
    ("DDRP-12.zip", False, {"DDRP-nn"}),
    ("DDRPBD-07.zip", False, {"DDRP-nn"}),
    ("DDRP-123.zip", False, set()),             # 数字有 3 位
    ("DDRPBC-07.zip", False, set()),            # 既非 DDRP- 也非 DDRPBD-

    # ---------- (3) EMM-nnn / (4) EMMnn ----------
    ("EMM-123.doc", False, {"EMM-nnn"}),
    ("EMM-12.doc", False, set()),               # EMM- 后仅 2 位数字
    ("EMM45.doc", False, {"EMMnn"}),
    ("EMM456.doc", False, set()),               # 3 位数字不算“恰好 2 位”
    ("EMM-123_EMM45.doc", False, {"EMM-nnn", "EMMnn"}),

    # ---------- (5) GDDnnnn ----------
    ("GDD1234.pdf", False, {"GDDnnnn"}),
    ("GDD-5678.pdf", False, {"GDDnnnn"}),
    ("GDD123.pdf", False, set()),

    # ---------- (6) IEK-nnn ----------
    ("IEK-789.txt", False, {"IEK-nnn"}),

    # ---------- (7) ibnnnn ----------
    ("ib1234.dat", False, {"ibnnnn"}),
    ("IB12345.dat", False, set()),

    # ---------- (8) ML-nnn / (9) NG-nnn ----------
    ("ML-345.txt", False, {"ML-nnn"}),
    ("NG-678.txt", False, {"NG-nnn"}),

    # ---------- (10)(11)(12) NX- / CNX- / NXX- ----------
    ("NX-12.txt", False, {"NX-nn"}),
    ("ANX-34.txt", False, {"NX-nn"}),            # 前面是 A，不是 C，仍算 NX-nn
    ("CNX-56.txt", False, {"CNX-nn"}),           # 只算 CNX-nn，不算 NX-nn
    ("NXX-78.txt", False, {"NXX-nn"}),           # NX 后面是 X 不是 -，不算 NX-nn

    # ---------- (13) PPMnnn / (14) SED-nnn ----------
    ("PPM123.txt", False, {"PPMnnn"}),
    ("PPM-456.txt", False, {"PPMnnn"}),
    ("SED789.txt", False, {"SED-nnn"}),
    ("SED-789.txt", False, {"SED-nnn"}),

    # ---------- (15) TMDV-nn / TSDV-nn / (16) SSDV-nn ----------
    ("TMDV-12.txt", False, {"TMDV-nn"}),
    ("TSDV-13.txt", False, {"TSDV-nn"}),
    ("SSDV-14.txt", False, {"SSDV-nn"}),
    ("SSDV-145.txt", False, {"SSDV-nn"}),
    ("SSDV-1456.txt", False, set()),
    ("TMDV-12_TSDV-13.txt", False, {"TMDV-nn", "TSDV-nn"}),

    # ---------- (17) uh201-nnn-nnnnnn ----------
    ("uh201-123-456789.txt", False, {"uh201-nnn-nnnnnn"}),
    ("uh201-123-4567890.txt", False, set()),     # 末段 7 位

    # ---------- (18) n空（仅文件夹）----------
    ("12 客户资料", True, {"n空"}),
    ("0 临时", True, {"n空"}),
    ("30 上限", True, {"n空"}),
    ("31 超限", True, set()),
    ("01 前导零", True, set()),
    ("12 客户资料", False, set()),               # 文件不适用文件夹规则

    # ---------- (19)(20) nnn- / nnnn- ----------
    ("123-订单", True, {"nnn-"}),
    ("1234-订单", True, {"nnnn-"}),
    ("12345-订单", True, set()),

    # ---------- (21) DM ----------
    ("HAC1234.txt", False, {"DM"}),
    ("HAT12345.txt", False, {"DM"}),
    ("HAC123456.txt", False, set()),
    ("HAC123.txt", False, set()),

    # ---------- (22)(23) DZnnn / DZ-nnn ----------
    ("DZ123.txt", False, {"DZnnn"}),
    ("DZ-456.txt", False, {"DZ-nnn"}),
    ("DZ123_DZ-456.txt", False, {"DZnnn", "DZ-nnn"}),
]


def selftest() -> int:
    """跑一遍内置用例，验证每条规则的正例 / 反例。"""
    print("=" * 72)
    print(f"规则自检：共 {len(SELFTEST_CASES)} 个用例")
    print("=" * 72)
    failed = 0
    for name, is_dir, expected in SELFTEST_CASES:
        actual = {rule.key for rule in matched_rules(name, is_dir)}
        if actual != expected:
            failed += 1
            kind = "文件夹" if is_dir else "文件"
            print(f"[失败] {name!r}（{kind}） 期望 {sorted(expected)} 实际 {sorted(actual)}")
    if failed:
        print(f"结果：{failed} 个用例未通过")
    else:
        print("结果：全部用例通过")
    return 1 if failed else 0


# =============================================================================
# 七、命令行入口
# =============================================================================

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="organize_by_name.py",
        description="按名称规则扫描并分类归档子项（默认预演，加 --apply 才真正移动）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--scan-dir", type=Path, default=DEFAULT_SCAN_DIR,
                        help=f"要扫描的目录（只处理它的直接子项）。默认：{DEFAULT_SCAN_DIR}")
    parser.add_argument("--archive-dir", type=Path, default=None,
                        help=f"归档根目录，每个规则对应它下面的一个子目录。默认：<扫描目录>/{ARCHIVE_DIR_NAME}")
    parser.add_argument("--csv", type=Path, default=None,
                        help="核对表 CSV 的完整路径。默认：result/ 下自动带时间戳生成")
    parser.add_argument("--apply", action="store_true",
                        help="真正执行移动（不加该参数时只生成核对表，不动任何文件）")
    parser.add_argument("--selftest", action="store_true",
                        help="运行内置规则自检用例后退出")
    return parser


def build_config(args: argparse.Namespace) -> Config:
    scan_dir = args.scan_dir.expanduser()
    archive_root = (args.archive_dir.expanduser() if args.archive_dir
                    else scan_dir / ARCHIVE_DIR_NAME)
    multi_dir = archive_root / MANUAL_MULTI_NAME
    unmatched_dir = archive_root / MANUAL_UNMATCHED_NAME
    conflict_dir = archive_root / MANUAL_CONFLICT_NAME
    if args.csv:
        csv_path = args.csv.expanduser()
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = RESULT_CSV_DIR / f"{RESULT_CSV_PREFIX}{stamp}.csv"
    return Config(
        scan_dir=scan_dir, archive_root=archive_root,
        multi_dir=multi_dir, unmatched_dir=unmatched_dir,
        conflict_dir=conflict_dir, csv_path=csv_path, apply=args.apply,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.selftest:
        return selftest()
    cfg = build_config(args)
    rows = run(cfg)
    write_csv(cfg.csv_path, rows)
    print_total(cfg, rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
