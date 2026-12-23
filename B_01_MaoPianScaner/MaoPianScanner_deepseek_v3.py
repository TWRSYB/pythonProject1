#!/usr/bin/env python3
"""
按扫描目录下子项名称进行分类归档（支持 A/B 分级优先级）
"""
import argparse
import csv
import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional


# ---------- 附加校验函数 ----------
def _has_valid_mmddyy(name: str) -> bool:
    """
    在名称中查找是否存在一个"真实存在"的 MMddyy 日期。
    正则只能筛出 6 位数字串，用 datetime 做真实日历校验：
      - 023020 → 2月30日 → 非法（strptime 抛 ValueError）
      - 043120 → 4月31日 → 非法
      - 022924 → 2024-02-29 → 合法（闰年）
    说明：%y 在 Python 中 00-68 → 2000-2068，69-99 → 1969-1999。
    业务上 MMddyy 一般是近期年份，够用；若要显式按 20xx 解释可自行换算。
    """
    for m in re.finditer(r'(?<!\d)(\d{6})(?!\d)', name):
        try:
            datetime.strptime(m.group(1), '%m%d%y')
            return True
        except ValueError:
            continue
    return False


# ---------- 规则数据结构 ----------
@dataclass
class Rule:
    """
    单条分类规则。

    字段说明：
      - id          分类名，同时也是归档子目录名
      - pattern     正则表达式，全程 re.IGNORECASE（字母不区分大小写）
      - level       优先级等级：'A' 或 'B'（需求 1）。
                    默认 'A'；仅 4 条规则为 'B'。
      - folder_only True 表示仅对文件夹生效（规则 18/19/20）
      - validator   可选，正则命中后的二次校验函数，返回 True 才视为命中
      - archive_dir 可选，手动指定该分类的归档目录（需求 2）。
                    None（默认）→ 使用 <scan_dir>/_archive/<level>/<id>/
                    相对路径   → 相对 scan_dir 解析
                    绝对路径   → 原样使用
      - enabled     False 时跳过该规则（临时禁用某条规则的调试开关）
      - note        备注，仅用于自文档化，不参与匹配

    匹配流程（match 方法）：
      enabled 为 False          → False
      folder_only 不满足        → False
      正则未命中                → False
      validator 返回 False      → False
      否则                      → True
    """
    id: str
    pattern: str
    level: str = 'A'
    folder_only: bool = False
    validator: Optional[Callable[[str], bool]] = None
    archive_dir: Optional[str] = None
    enabled: bool = True
    note: str = ''

    def __post_init__(self):
        if self.level not in ('A', 'B'):
            raise ValueError(f'Rule {self.id!r} 的 level 必须是 A 或 B，实际为 {self.level!r}')
        self._regex = re.compile(self.pattern, re.IGNORECASE)

    def match(self, name: str, is_dir: bool) -> bool:
        if not self.enabled:
            return False
        if self.folder_only and not is_dir:
            return False
        if not self._regex.search(name):
            return False
        if self.validator is not None and not self.validator(name):
            return False
        return True


# ---------- 目录配置 ----------
ARCHIVE_DIRNAME = '_archive'             # 归档根目录（A/B 分级在其下）
MANUAL_DIRNAME = '_manual_review'        # 待人工处理的根目录
MANUAL_MULTI_SUBDIR = 'multiple'         # 多规则命中
MANUAL_UNMATCHED_SUBDIR = 'unmatched'    # 未命中任何规则
DUP_DIRNAME = '_duplicates'              # 归档目标重名冲突


# ---------- 规则清单 ----------
# 数字"恰好 N 位"统一用 (?<!\d)...(?!\d) 防止在长数字串中间截断。
# 所有正则统一 re.IGNORECASE（字母不区分大小写）。
#
# 需求 1 分级说明：
#   A 级 —— 除 n空 / nnn- / nnnn- / DM 外的所有规则
#   B 级 —— n空 / nnn- / nnnn- / DM
#   匹配顺序：先跑 A 级，只要 A 级有任何命中就停止，不再跑 B 级。
#
# 需求 2 手动归档目录：
#   直接在对应 Rule 上加 archive_dir='...' 即可覆盖默认路径。
#   例如：Rule('1Pondo', r'...', archive_dir='/mnt/nas/archive/Pondo')
RULES = [
    # 规则(1) 1Pondo：同时包含 1Pondo / 1Pon / 一本道 之一，且包含一个合法的 MMddyy 日期。
    Rule('1Pondo',
         r'^(?=.*(?:1Pondo|1Pon|一本道))(?=.*(?<!\d)\d{6}(?!\d))',
         validator=_has_valid_mmddyy),

    Rule('10musume',
         r'^(?=.*(?:10musume|10mu))(?=.*(?<!\d)\d{6}(?!\d))',
         validator=_has_valid_mmddyy),

    Rule('AYL-nnn',  r'ayl-\d{3}(?!\d)'),
    Rule('BD-Gnn',   r'BD-G\d{2}(?!\d)'),
    Rule('BD-Mnn',   r'BD-M\d{2}(?!\d)'),
    Rule('BE-nn',   r'(?:BE|OD-BE)-?\d{2}(?!\d)'),
    Rule('BT-nn',    r'BT-\d{2,3}(?!\d)'),

    Rule('Caribbean',
         r'^(?=.*(?:Caribbean|carib|加勒比))(?=.*(?<!\d)\d{6}(?!\d))',
         validator=_has_valid_mmddyy),

    Rule('CCDV-nn',  r'CCDV-\d{2,3}(?!\d)'),
    Rule('CDR-nnn',  r'CDR-\d{3}(?!\d)'),

    # 规则(2) CDRP-nn：包含 CDRP- 或 CDRPBD-，其后恰好跟 2 位数字。
    Rule('CDRP-nn',  r'(?:cdrp-|cdrpbd-)\d{2}(?!\d)'),

    Rule('Cospuri',  r'Cospuri'),
    Rule('CSET-nnn', r'CSET-\d{3}(?!\d)'),
    Rule('CT-nn',    r'CT-\d{2}(?!\d)'),
    Rule('CWDV-nn',  r'(?:CWDV-|CW3D2DBD-)\d{2}(?!\d)'),
    Rule('CWP-nn',   r'(?:CWP-|CWPBD-)\d{2,3}(?!\d)'),

    # 规则(22) CZnnn：包含 CZ，其后恰好跟 3 位数字。
    Rule('CZnnn',    r'cz\d{3}(?!\d)'),

    # 规则(23) CZ-nnn：包含 CZ-，其后恰好跟 3 位数字。
    Rule('CZ-nnn',   r'cz-\d{3}(?!\d)'),

    # 规则(3) DMM-nnn：包含 DMM-，其后恰好跟 3 位数字。
    Rule('DMM-nnn',  r'dmm-\d{3}(?!\d)'),

    # 规则(4) DMMnn：包含 DMM，其后恰好跟 2 位数字（注意与 EMM-nnn 区分：无连字符）。
    Rule('DMMnn',    r'dmm\d{2}(?!\d)'),

    Rule('DR-nn',    r'DR-\d{2}(?!\d)'),
    Rule('DRC-nnn',  r'DRC-\d{3}(?!\d)'),
    Rule('DRCD-nn',  r'DRCD-\d{2}(?!\d)'),
    Rule('DRG-nn',   r'(?:DRG-|DRGBD-)\d{2}(?!\d)'),
    Rule('DSAM-nn',  r'DSAM-\d{2,3}(?!\d)'),
    Rule('DSAMD-nn', r'(?:DSAMD-|DSAMBD-)\d{2}(?!\d)'),
    Rule('DT-nn',    r'DT-\d{2,3}(?!\d)'),
    Rule('DV-nn', r'(?<![A-Z])DV-\d{2,3}(?!\d)'),
    Rule('DWI-nn',   r'DWI-\d{2}(?!\d)'),

    Rule('EB-nn',   r'EB-\d{2}(?!\d)'),

    Rule('FC2',
         r'^(?=.*FC2)(?=.*(?:PPV|(?<!\d)\d{6,7}(?!\d)))'),

    # 规则(5) FDDnnnn：包含 FDD 或 FDD-，其后恰好跟 4 位数字。
    Rule('FDDnnnn',  r'fdd-?\d{4}(?!\d)'),

    Rule('FH-nn',    r'FH-\d{2}(?!\d)'),
    Rule('FMX-nnn',  r'FMX-\d{3}(?!\d)'),
    Rule('FP-nnn',   r'FP-\d{3}(?!\d)'),
    Rule('FZ-nnn',   r'(?:FZ-|Fuzz_Vol\.)\d{2}(?!\d)'),

    Rule('gachi-nnn',  r'(?:gachi-|gachi)\d{3,4}(?!\d)'),
    Rule('gachig-nnn', r'(?:gachig-|gachig)\d{3,4}(?!\d)'),
    Rule('gachip-nnn', r'(?:gachip-|gachip)\d{3,4}(?!\d)'),

    Rule('gedonn',   r'gedo\d{2,4}(?!\d)'),
    Rule('GO-nn',    r'GO-\d{2,4}(?!\d)'),
    Rule('GOD-nn',    r'GOD-\d{2}(?!\d)'),

    # 规则(6) HEY-nnn：包含 HEY-，其后恰好跟 3 位数字。
    Rule('HEY-nnn',  r'HEY-\d{3}(?!\d)'),
    Rule('Heydouga', r'Heydouga'),
    Rule('HEYZO-nnnn',
         r'(?:HEYZO-|HEYZO |heyzo_hd_|heyzo_lt_|heyzo_|\(Heyzo\)\(|HEYZO)\d{4}(?!\d)'),

    Rule('JAV-nnnnn',    r'JAV-\d{5}(?!\d)'),
    Rule('JG-nn',        r'JG-\d{2}(?!\d)'),
    Rule('jukujo--nnnn', r'(?:jukujo-|Jukujo-club-)\d{4}(?!\d)'),
    Rule('jupnnnn',      r'jup\d{4}(?!\d)'),

    # 规则(7) kbnnnn：包含 kb，其后恰好跟 4 位数字。
    Rule('knnnn',     r'k\d{4}(?!\d)'),
    Rule('kbnnnn',    r'kb\d{4}(?!\d)'),

    # 原写法 ^(?=.*(?:...)) 对 re.search 而言是冗余包装，直接写成 "A|B"。
    Rule('KG-nn',     r'kg-\d{2}(?!\d)|kamikaze girls vol\.'),
    Rule('KIN8-nnnn', r'KIN8-\d{4}(?!\d)'),
    Rule('KP-nnn',    r'(?<!SS)KP-\d{3}(?!\d)|Kamikaze Premium'),
    Rule('KSC-nn',    r'(?:KSC-|KSC)\d{2}(?!\d)'),
    Rule('KST-nnn',   r'KST-\d{3}(?!\d)|Kamikaze Street'),
    Rule('KTG-nnn',   r'KTG-\d{3}(?!\d)'),

    Rule('LAF-nn',    r'(?:LAF-|LAFBD-)\d{2}(?!\d)'),

    # 规则(8) LL-nnn：包含 LL-，其后恰好跟 3 位数字。
    Rule('LL-nnn',    r'll-\d{3}(?!\d)'),
    Rule('LLDV-nn',   r'LLDV-\d{2,3}(?!\d)'),

    Rule('MDnn',      r'MD\d{2}(?!\d)'),

    # 规则(9) MG-nnn：包含 MG-，其后恰好跟 3 位数字。
    Rule('MCB-nn',    r'MCB-\d{2}(?!\d)'),
    Rule('MCDV-nn',   r'(?:MCDV|MCB3DBD)-\d{2}(?!\d)'),
    Rule('MER-nn',    r'MER-\d{2}(?!\d)'),
    Rule('MF-nnn',    r'MF-\d{3}(?!\d)'),
    Rule('MG-nnn',    r'mg-\d{3}(?!\d)'),
    Rule('MKD-nnn',   r'(?:MKD-\d{3}(?!\d)|MIKADO Vol\.)'),
    Rule('MKD-Snn',   r'(?:MKD|MKBD)-S\d{2,3}(?!\d)'),
    Rule('MKDV-nn',   r'MKDV-\d{2}(?!\d)'),
    Rule('mldonnn',   r'mldo\d{3}(?!\d)'),
    Rule('MMDV-nn',   r'MMDV-\d{2,3}(?!\d)'),
    Rule('MTYnnn',   r'MTY\d{3}(?!\d)'),
    Rule('MUD-nn',    r'(?:MUD|MUBD)-\d{2}(?!\d)'),
    Rule('MW-nn',     r'MW-\d{2}(?!\d)'),

    # 规则(10) MX-nn：包含 MX-（但不能是 FMX-），其后恰好跟 2 位数字。
    #   若要严格按"不能是 FMX-"实现，改为 r'(?<!f)mx-\d{2}(?!\d)'；
    #   当前沿用原实现，未加负向后顾。
    Rule('MX-nn',     r'(?<!f)mx-\d{2}(?!\d)'),
    Rule('MXX--nn',   r'MXX--\d{2,3}(?!\d)'),

    Rule('nnnnn',     r'n[012]\d{3}(?!\d)'),
    Rule('NLAn',      r'NLA\d{1,2}(?!\d)'),

    Rule('OD-nn',     r'(?<!G)OD-\d{2}(?!\d)'),

    Rule('OPCnnn',    r'OPC-?\d{3}(?!\d)'),

    # 规则(13) OPMnnn：包含 OPM 或 OPM-，其后恰好跟 3 位数字。
    Rule('OPMnnn',    r'opm-?\d{3}(?!\d)'),

    Rule('PA-nn',    r'PA-\d{2}(?!\d)'),
    Rule('pacopacomama',
         r'^(?=.*(?:pacopacomama|paco))(?=.*(?<!\d)\d{6}(?!\d))',
         validator=_has_valid_mmddyy),
    Rule('PB-nnn', r'PB-\d{3}(?!\d)'),
    Rule('PINK-nnn', r'PINK-\d{3}(?!\d)'),
    Rule('PT-nn', r'PT-\d{2,3}(?!\d)'),


    Rule('QC-nnn', r'QC-\d{3}(?!\d)'),
    Rule('QE-nnn', r'QE-\d{3}(?!\d)'),

    # 规则(14) RED-nnn：包含 RED 或 RED-，其后恰好跟 3 位数字。
    Rule('RED-nnn',   r'red-?\d{3}(?!\d)'),
    Rule('RHJ-nnn',   r'RHJ-?\d{3}(?!\d)'),


    Rule('S2M-nnn',   r'(?:S2M|S2MBD)-\d{3}(?!\d)'),
    Rule('S2MCR-nn',   r'S2MCR-\d{2}(?!\d)'),

    Rule('SHD-nn',   r'SHD-?\d{2}(?!\d)'),
    Rule('SKY-nnn',   r'SKY-?\d{3}(?!\d)'),
    Rule('SKYHD-nnn',   r'SKYHD-?\d{3}(?!\d)'),
    Rule('SM4H-nn',   r'SM4H-\d{2}(?!\d)'),
    Rule('SMD-nn',   r'(?:SMD|SMBD)-\d{2,3}(?!\d)'),

    # 规则(15) SMDV-nn：包含 SMDV-，其后恰好跟 2 位数字。
    Rule('SMDV-nn',   r'smdv-\d{2}(?!\d)'),

    Rule('SMR-nn',   r'SMR-\d{2}(?!\d)'),

    # 规则(16) SSDV-nn：包含 SSDV-，其后恰好跟 2~3 位数字。
    Rule('SSDV-nn',   r'ssdv-\d{2,3}(?!\d)'),

    Rule('SSKJ-nnn',   r'SSKJ-\d{3}(?!\d)'),
    Rule('SSKP-nnn',   r'SSKP-\d{3}(?!\d)'),
    Rule('SSKX-nnn',   r'SSKX-\d{3}(?!\d)'),

    Rule('STAR-nnn',   r'STAR-\d{3}(?!\d)'),
    Rule('STARS-nnn',   r'STARS-\d{3}(?!\d)'),

    Rule('TG-nn', r'(?<!D)(?<!K)TG-\d{2}(?!\d)'),

    # 规则(17) th101-nnn-nnnnnn：包含 th101-，其后恰好跟 3 位数字再跟 -6 位数字。
    Rule('th101-nnn-nnnnnn', r'th101-\d{3}-\d{6}(?!\d)'),

    Rule('TRG-nnn',   r'TRG-\d{3}(?!\d)'),
    Rule('TRP-nnn',   r'TRP-\d{3}(?!\d)'),
    Rule('TW-nnnnn',   r'TW-\d{5}(?!\d)'),

    Rule('urabukkake-nn',   r'urabukkake'),

    Rule('XV-nn',   r'XV-?\d{2}(?!\d)'),
    Rule('XXX-AV-nnn',   r'XXX-?AV-\d{3,5}(?!\d)'),

    # ---------- B 级规则 ----------
    # 需求 1：以下 4 条为 B 级，只有在 A 级完全没有命中时才会被匹配。

    # 规则(18) n空：必须是文件夹，名称以"数字 + 一个空格 + 其他字符串"开头，
    #   数字不能有先导 0 且不能大于 30。
    Rule('n空',   r'^(?:[1-9]|[12]\d|30) .+$',
         level='B', folder_only=True),

    # 规则(19) nnn-：必须是文件夹，名称以 3 位数字 + '-' 开头，后面跟其他字符串。
    Rule('nnn-',  r'^\d{3}-.+$',
         level='B', folder_only=True),

    # 规则(20) nnnn-：必须是文件夹，名称以 4 位数字 + '-' 开头，后面跟其他字符串。
    Rule('nnnn-', r'^\d{4}-.+$',
         level='B', folder_only=True),

    # 规则(21) DM：名称以 HAC 或 HAT 开头，其后恰好跟 4~5 位数字。
    Rule('DM',    r'^(?:hac|hat)\d{4,5}(?!\d)',
         level='B'),
]


# ---------- 核心逻辑 ----------
def classify(name: str, is_dir: bool, rules=RULES):
    """
    按 A → B 优先级依次匹配；一旦某级有命中即停止。

    返回值 (level, hits)：
      - ('A', [Rule, ...])   A 级有命中（1 条或多条）
      - ('B', [Rule, ...])   A 级无命中，B 级有命中（1 条或多条）
      - ('',  [])            两级都无命中
    """
    hits_a = [r for r in rules if r.level == 'A' and r.match(name, is_dir)]
    if hits_a:
        return 'A', hits_a

    hits_b = [r for r in rules if r.level == 'B' and r.match(name, is_dir)]
    if hits_b:
        return 'B', hits_b

    return '', []


def resolve_archive_dir(scan_dir: Path, rule: Rule) -> Path:
    """
    解析某条规则的归档目录。

    需求 2：
      - rule.archive_dir 非 None → 使用配置的路径
          * 绝对路径 → 原样使用
          * 相对路径 → 相对 scan_dir 解析
      - rule.archive_dir 为 None → 默认结构：
          <scan_dir>/_archive/<level>/<id>/
    """
    if rule.archive_dir:
        p = Path(rule.archive_dir)
        return p if p.is_absolute() else scan_dir / p
    return scan_dir / ARCHIVE_DIRNAME / rule.level / rule.id


def resolve_collision(dest: Path) -> Path:
    """目标已存在时，用 'name (1).ext' 方式避让，绝不覆盖"""
    if not dest.exists():
        return dest
    stem, suffix, parent = dest.stem, dest.suffix, dest.parent
    i = 1
    while True:
        candidate = parent / f'{stem} ({i}){suffix}'
        if not candidate.exists():
            return candidate
        i += 1


def run(scan_dir: str, dry_run: bool = True, rules=RULES):
    scan_dir = Path(scan_dir).resolve()
    if not scan_dir.is_dir():
        raise SystemExit(f'扫描目录不存在: {scan_dir}')

    archive_root   = scan_dir / ARCHIVE_DIRNAME
    manual_root    = scan_dir / MANUAL_DIRNAME
    multiple_root  = manual_root / MANUAL_MULTI_SUBDIR
    unmatched_root = manual_root / MANUAL_UNMATCHED_SUBDIR
    dup_root       = scan_dir / DUP_DIRNAME

    # 扫描时要跳过的目录：
    #   1) 固定三个目录：_archive / _manual_review / _duplicates
    #   2) 任何 Rule.archive_dir 若指向 scan_dir 内的顶层目录，也跳过，
    #      避免下次扫描时把已归档内容当待处理项。
    skip_paths = {
        archive_root.resolve(),
        manual_root.resolve(),
        dup_root.resolve(),
    }
    for r in rules:
        if r.archive_dir:
            p = Path(r.archive_dir)
            target = p if p.is_absolute() else scan_dir / p
            try:
                rel = target.resolve().relative_to(scan_dir)
                if len(rel.parts) == 1:
                    skip_paths.add(target.resolve())
            except ValueError:
                pass  # 指向 scan_dir 之外，无需跳过

    rows = []
    for item in sorted(scan_dir.iterdir(), key=lambda p: p.name):
        if item.resolve() in skip_paths:
            continue

        is_dir = item.is_dir()
        level, hits = classify(item.name, is_dir, rules)

        if len(hits) == 0:
            # 需求 5：未命中任何规则 → 待人工（未命中目录）
            action = 'manual_unmatched'
            dest = resolve_collision(unmatched_root / item.name)
        elif len(hits) > 1:
            # 需求 4：命中多条 → 待人工（多规则命中目录）
            action = 'manual_multiple'
            dest = resolve_collision(multiple_root / item.name)
        else:
            # 需求 3：只命中一条 → 归档到 <rule.archive_dir> 或 <级别>/<归档根>/<分类>
            rule = hits[0]
            dest = resolve_archive_dir(scan_dir, rule) / item.name
            if dest.exists():
                # 需求 10：归档目录已有同名项 → 转入重复区待人工
                action = 'duplicate_conflict'
                dest = resolve_collision(dup_root / item.name)
            else:
                action = 'archive'

        rows.append({
            'name': item.name,
            'type': 'dir' if is_dir else 'file',
            'level': level,
            'matched_rules': ';'.join(r.id for r in hits),
            'action': action,
            'target': str(dest),
            'status': 'dry-run' if dry_run else 'moved',
        })

        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(item), str(dest))

    return rows


def write_csv(rows, path: Path):
    """需求 8：输出 CSV 供业务员核对（utf-8-sig 保证 Excel 中文不乱码）"""
    fields = ['name', 'type', 'level', 'matched_rules', 'action', 'target', 'status']
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description='按规则分类归档扫描目录下的子项')
    parser.add_argument('scan_dir', nargs='?', default=None,
                        help='要扫描的目录（不传则运行时交互输入）')
    parser.add_argument('--execute', action='store_true',
                        help='真正执行移动（不加此开关则只演练 + 生成 CSV）')
    parser.add_argument('--csv', default=None,
                        help='CSV 输出路径（默认带时间戳自动生成）')
    args = parser.parse_args()

    scan_dir = args.scan_dir
    if not scan_dir:
        while True:
            scan_dir = input('请输入要扫描的目录（可直接把文件夹拖进窗口）: ').strip().strip('"')
            if scan_dir and Path(scan_dir).is_dir():
                break
            print(f'目录不存在: {scan_dir!r}，请重新输入。')

    dry_run = not args.execute
    if dry_run:
        print('*** 调试/演练模式：不移动文件，仅生成 CSV ***', file=sys.stderr)
    else:
        print('*** 执行模式：将移动文件 ***', file=sys.stderr)

    rows = run(scan_dir, dry_run=dry_run)

    csv_path = Path(args.csv) if args.csv else Path(
        f'classification_{datetime.now():%Y%m%d_%H%M%S}.csv'
    )
    write_csv(rows, csv_path)

    print(f'共处理 {len(rows)} 项，统计: {dict(Counter(r["action"] for r in rows))}',
          file=sys.stderr)
    print(f'CSV 已输出: {csv_path}', file=sys.stderr)


if __name__ == '__main__':
    main()