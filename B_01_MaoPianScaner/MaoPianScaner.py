#!/usr/bin/env python3
"""
按扫描目录下子项名称进行分类归档
"""
import argparse
import csv
import re
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path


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


# ---------- 规则定义 ----------
# 每条规则结构: (规则ID, 正则表达式, 是否仅文件夹, 附加校验函数或 None)
#   - 正则匹配使用 re.search，全程 re.IGNORECASE（字母不区分大小写）
#   - 数字"恰好 N 位"统一用 (?<!\d)...(?!\d) 防止在长数字串中间截断
#   - 附加校验函数：正则命中后再调用，返回 True 才视为命中该规则
RULE_SPEC = [
    # (1) 1Pondo：
    #     同时包含 1Pondo / 1Pon / 一本道 之一，且包含一个合法的 MMddyy 日期。
    #     正则只做粗筛（关键词 + 6 位连续数字）；日期是否真实存在
    #     由 _has_valid_mmddyy 二次校验，可拒绝"2月30日"这类非法日期。
    ('1Pondo',
     r'^(?=.*(?:1Pondo|1Pon|一本道))(?=.*(?<!\d)\d{6}(?!\d))',
     False, _has_valid_mmddyy),

    ('10musume',
     r'^(?=.*(?:10musume|10mu))(?=.*(?<!\d)\d{6}(?!\d))',
     False, _has_valid_mmddyy),

    ('AYL-nnn', r'ayl-\d{3}(?!\d)', False, None),
    ('BD-Gnn', r'BD-G\d{2}(?!\d)', False, None),
    ('BD-Mnn', r'BD-M\d{2}(?!\d)', False, None),
    ('BT-nn', r'BT-\d{2,3}(?!\d)', False, None),

    ('Caribbean',
     r'^(?=.*(?:Caribbean|carib|加勒比))(?=.*(?<!\d)\d{6}(?!\d))',
     False, _has_valid_mmddyy),

    ('CCDV-nn', r'CCDV-\d{2,3}(?!\d)', False, None),
    ('CDR-nnn', r'CDR-\d{3}(?!\d)', False, None),

    # (2) CDRP-nn：
    #     包含 CDRP- 或 CDRPBD-，其后恰好跟 2 位数字。
    ('CDRP-nn', r'(?:cdrp-|cdrpbd-)\d{2}(?!\d)', False, None),

    ('Cospuri', r'Cospuri', False, None),
    ('CSET-nnn', r'CSET-\d{3}(?!\d)', False, None),
    ('CT-nn', r'CT-\d{2}(?!\d)', False, None),
    ('CWDV-nn', r'(?:CWDV-|CW3D2DBD-)\d{2}(?!\d)', False, None),
    ('CWP-nn', r'(?:CWP-|CWPBD-)\d{2,3}(?!\d)', False, None),

    # (22) CZnnn：
    #      包含 CZ，其后恰好跟 3 位数字。
    ('CZnnn', r'cz\d{3}(?!\d)', False, None),

    # (23) CZ-nnn：
    #      包含 CZ-，其后恰好跟 3 位数字。
    ('CZ-nnn', r'cz-\d{3}(?!\d)', False, None),

    # (3) DMM-nnn：
    #     包含 DMM-，其后恰好跟 3 位数字。
    ('DMM-nnn', r'dmm-\d{3}(?!\d)', False, None),

    # (4) DMMnn：
    #     包含 DMM，其后恰好跟 2 位数字（注意与 EMM-nnn 区分：无连字符）。
    ('DMMnn', r'dmm\d{2}(?!\d)', False, None),

    ('DR-nn', r'DR-\d{2}(?!\d)', False, None),
    ('DRC-nnn', r'DRC-\d{3}(?!\d)', False, None),
    ('DRCD-nn', r'DRCD-\d{2}(?!\d)', False, None),
    ('DRG-nn', r'(?:DRG-|DRGBD-)\d{2}(?!\d)', False, None),
    ('DSAM-nn', r'DSAM-\d{2,3}(?!\d)', False, None),
    ('DSAMD-nn', r'(?:DSAMD-|DSAMBD-)\d{2}(?!\d)', False, None),
    ('DT-nn', r'DT-\d{2,3}(?!\d)', False, None),
    ('DWI-nn', r'DWI-\d{2}(?!\d)', False, None),

    ('FC2',
     r'^(?=.*FC2)(?=.*(?:PPV|(?<!\d)\d{6,7}(?!\d)))',
     False, None),

    # (5) FDDnnnn：
    #     包含 FDD 或 FDD-，其后恰好跟 4 位数字。
    ('FDDnnnn', r'fdd-?\d{4}(?!\d)', False, None),
    ('FH-nn', r'FH-\d{2}(?!\d)', False, None),
    ('FMX-nnn', r'FMX-\d{3}(?!\d)', False, None),
    ('FP-nnn', r'FP-\d{3}(?!\d)', False, None),
    ('FZ-nnn', r'(?:FZ-|Fuzz_Vol\.)\d{2}(?!\d)', False, None),

    ('gachi-nnn', r'(?:gachi-|gachi)\d{3,4}(?!\d)', False, None),
    ('gachig-nnn', r'(?:gachig-|gachig)\d{3,4}(?!\d)', False, None),
    ('gachip-nnn', r'(?:gachip-|gachip)\d{3,4}(?!\d)', False, None),

    ('gedonn', r'gedo\d{2,4}(?!\d)', False, None),
    ('GO-nn', r'GO-\d{2,4}(?!\d)', False, None),

    # (6) HEY-nnn：
    #     包含 HEY-，其后恰好跟 3 位数字。
    ('HEY-nnn', r'HEY-\d{3}(?!\d)', False, None),
    ('Heydouga', r'Heydouga', False, None),
    ('HEYZO-nnnn', r'(?:HEYZO-|HEYZO |heyzo_hd_|heyzo_lt_|heyzo_|\(Heyzo\)\(|HEYZO)\d{4}(?!\d)', False, None),

    ('JAV-nnnnn', r'JAV-\d{5}(?!\d)', False, None),
    ('JG-nn', r'JG-\d{2}(?!\d)', False, None),
    ('jukujo--nnnn', r'(?:jukujo-|Jukujo-club-)\d{4}(?!\d)', False, None),
    ('jupnnnn', r'jup\d{4}(?!\d)', False, None),

    # (7) kbnnnn：
    #     包含 kb，其后恰好跟 4 位数字。
    ('knnnn', r'k\d{4}(?!\d)', False, None),
    ('kbnnnn', r'kb\d{4}(?!\d)', False, None),
    ('KG-nn', r'^(?=.*(?:kg-\d{2}(?!\d)|kamikaze girls vol\.))', False, None),
    ('KIN8-nnnn', r'KIN8-\d{4}(?!\d)', False, None),
    ('KP-nnn', r'^(?=.*(?:KP-\d{3}(?!\d)|Kamikaze Premium))', False, None),
    ('KSC-nn', r'(?:KSC-|KSC)\d{2}(?!\d)', False, None),
    ('KST-nnn', r'^(?=.*(?:KST-\d{3}(?!\d)|Kamikaze Street))', False, None),
    ('KTG-nnn', r'KTG-\d{3}(?!\d)', False, None),

    ('LAF-nn', r'(?:LAF-|LAFBD-)\d{2}(?!\d)', False, None),
    # (8) LL-nnn：
    #     包含 LL-，其后恰好跟 3 位数字。
    ('LL-nnn', r'll-\d{3}(?!\d)', False, None),
    ('LLDV-nn', r'LLDV-\d{2,3}(?!\d)', False, None),

    ('MDnn', r'MD\d{2}(?!\d)', False, None),
    # (9) MG-nnn：
    #     包含 MG-，其后恰好跟 3 位数字。
    ('MCB-nn', r'MCB-\d{2}(?!\d)', False, None),
    ('MCDV-nn', r'(?:MCDV|MCB3DBD)-\d{2}(?!\d)', False, None),
    ('MER-nn', r'MER-\d{2}(?!\d)', False, None),
    ('MF-nnn', r'MF-\d{3}(?!\d)', False, None),
    ('MG-nnn', r'mg-\d{3}(?!\d)', False, None),
    ('MKD-nnn', r'(?:MKD-\d{3}(?!\d)|MIKADO Vol\.)', False, None),
    ('MKD-Snn', r'(?:MKD|MKBD)-S\d{2,3}(?!\d)', False, None),
    ('MKDV-nn', r'MKDV-\d{2}(?!\d)', False, None),
    ('mldonnn', r'mldo\d{3}(?!\d)', False, None),
    ('MMDV-nn', r'MMDV-\d{2,3}(?!\d)', False, None),
    ('MUD-nn', r'(?:MUD|MUBD)-\d{2}(?!\d)', False, None),
    ('MW-nn', r'MW-\d{2}(?!\d)', False, None),
    # (10) MX-nn：
    #      包含 MX-（但不能是 CMX-），其后恰好跟 2 位数字。
    # #      (?<!c) 负向后顾保证 MX- 前面不是字母 c（即排除 CMX-）。
    # ('NX-nn', r'(?<!c)nx-\d{2}(?!\d)', False, None),
    ('MX-nn', r'mx-\d{2}(?!\d)', False, None),
    ('MXX--nn', r'MXX--\d{2,3}(?!\d)', False, None),

    ('nnnnn', r'n\d{4}(?!\d)', False, None),
    ('NLAn', r'NLA\d{1,2}(?!\d)', False, None),



    # # (11) CNX-nn：
    # #      包含 CNX-，其后恰好跟 2 位数字。
    # ('CNX-nn', r'cnx-\d{2}(?!\d)', False, None),

    # (12) MXX-nn：
    #      包含 MXX-，其后恰好跟 2 位数字。
    ('MXX-nn', r'mxx-\d{2}(?!\d)', False, None),

    # (13) OPMnnn：
    #      包含 OPM 或 OPM-，其后恰好跟 3 位数字。
    ('OPMnnn', r'opm-?\d{3}(?!\d)', False, None),

    # (14) RED-nnn：
    #      包含 RED 或 RED-，其后恰好跟 3 位数字。
    ('RED-nnn', r'red-?\d{3}(?!\d)', False, None),

    # (15) SMDV-nn：
    #      包含 SMDV-，其后恰好跟 2 位数字。
    ('SMDV-nn', r'smdv-\d{2}(?!\d)', False, None),

    # (16) SSDV-nn：
    #      包含 SSDV-，其后恰好跟 2~3 位数字。
    ('SSDV-nn', r'ssdv-\d{2,3}(?!\d)', False, None),

    # (17) th101-nnn-nnnnnn：
    #      包含 th101-，其后恰好跟 3 位数字，再恰好跟 -6 位数字。
    ('th101-nnn-nnnnnn', r'th101-\d{3}-\d{6}(?!\d)', False, None),

    # (18) n空：
    #      必须是文件夹，名称以"数字 + 一个空格 + 其他字符串"开头，
    #      数字不能有先导 0 且不能大于 30。
    #      ^(?:[1-9]|[12]\d|30) 恰好枚举 1..30 且无先导 0；
    #      空格后面用 .+ 保证是非空的其他字符串。
    ('n空', r'^(?:[1-9]|[12]\d|30) .+$', True, None),

    # (19) nnn-：
    #      必须是文件夹，名称以 3 位数字 + '-' 开头，后面跟其他字符串。
    ('nnn-', r'^\d{3}-.+$', True, None),

    # (20) nnnn-：
    #      必须是文件夹，名称以 4 位数字 + '-' 开头，后面跟其他字符串。
    ('nnnn-', r'^\d{4}-.+$', True, None),

    # (21) DM：
    #      名称以 HAC 或 HAT 开头，其后恰好跟 4~5 位数字。
    #      ^ 锚定开头；\d{4,5}(?!\d) 防止后面还有第 6 位数字时误判。
    ('DM', r'^(?:hac|hat)\d{4,5}(?!\d)', False, None),

]

# 预编译：把每条规则整理成运行期结构
RULES = [
    {
        'id': rid,
        'regex': re.compile(pat, re.IGNORECASE),  # 需求 7：不区分大小写
        'folder_only': fo,  # 需求 18/19/20：仅文件夹
        'validator': validator,  # 正则命中后的二次校验
    }
    for rid, pat, fo, validator in RULE_SPEC
]

# 特殊目录名（同时也是"跳过不再处理"的名单）
ARCHIVE_DIRNAME = '_archive'  # 各分类归档目录的根
MANUAL_DIRNAME = '_manual_review'  # 待人工处理（多条命中 / 未命中）
DUP_DIRNAME = '_duplicates'  # 归档目录重名冲突


# ---------- 核心逻辑 ----------
def classify(name: str, is_dir: bool, rules=RULES):
    """返回命中的规则 ID 列表"""
    hits = []
    for r in rules:
        if r['folder_only'] and not is_dir:
            continue
        if r['regex'].search(name):
            v = r['validator']
            if v is not None and not v(name):
                continue  # 正则命中但二次校验未通过 → 不算命中
            hits.append(r['id'])
    return hits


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

    archive_root = scan_dir / ARCHIVE_DIRNAME
    manual_root = scan_dir / MANUAL_DIRNAME
    dup_root = scan_dir / DUP_DIRNAME
    skip_names = {ARCHIVE_DIRNAME, MANUAL_DIRNAME, DUP_DIRNAME}

    rows = []
    for item in sorted(scan_dir.iterdir(), key=lambda p: p.name):
        if item.name in skip_names:
            continue

        is_dir = item.is_dir()
        hits = classify(item.name, is_dir, rules)

        if len(hits) == 1:
            # 需求 3：只命中一条 → 归档到对应目录
            rule_id = hits[0]
            dest = archive_root / rule_id / item.name
            if dest.exists():
                # 需求 10：归档目录已有同名项 → 转入重复区待人工
                action = 'duplicate_conflict'
                dest = resolve_collision(dup_root / item.name)
            else:
                action = 'archive'
        elif len(hits) > 1:
            # 需求 4：命中多条 → 待人工分类
            action = 'manual_multiple'
            dest = resolve_collision(manual_root / item.name)
        else:
            # 需求 5：未命中任何规则 → 待人工分类
            action = 'manual_unmatched'
            dest = resolve_collision(manual_root / item.name)

        rows.append({
            'name': item.name,
            'type': 'dir' if is_dir else 'file',
            'matched_rules': ';'.join(hits),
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
    fields = ['name', 'type', 'matched_rules', 'action', 'target', 'status']
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description='按规则分类归档扫描目录下的子项')
    # 把位置参数改成可选，不传时交互式询问
    parser.add_argument('scan_dir', nargs='?', default=None,
                        help='要扫描的目录（不传则运行时交互输入）')
    parser.add_argument('--execute', action='store_true',
                        help='真正执行移动（不加此开关则只演练 + 生成 CSV）')
    parser.add_argument('--csv', default=None,
                        help='CSV 输出路径（默认带时间戳自动生成）')
    args = parser.parse_args()

    scan_dir = args.scan_dir
    if not scan_dir:
        # 交互式输入，直到给出一个存在的目录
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
