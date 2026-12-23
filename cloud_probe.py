#!/usr/bin/env python3
"""第 1 层：三网通用云端预筛排雷引擎（GitHub Actions 每日 3 次自动运行）。

职责：
  1. 聚合 18 个三网主力区域（电信 8 省 + 联通 8 省 + 移动 2 省）公开仓库已发布的运营商 udpxy 节点与模板（零全网扫描）
  2. 真拉 MPEG-TS 视频流 + PCR 码率 + ffprobe 分辨率/帧率校验，全面拦截 /status 假在线节点与假 4K
  3. 维护滑动 30 轮 node_history（在线率 / 503 满载率），产出机器可读的 pool.json 供本地秒级测速定制
  4. 同步产出 4 份云端直接可用订阅列表（live / live-telecom / live-unicom / live-mobile）与透明报表 STATUS.md
"""
import argparse
import datetime
import json
import os
import re
import sys
import threading
import urllib.parse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import iptv_core as c


# ---------------- 历史记录与共享权重加载 ----------------

def load_prev_pool(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def load_shared_profiles():
    """读取 profiles/*.json 汇总各运营商共享测速权重，用于云端默认排序参考。"""
    pdir = os.path.join(c.HERE, 'profiles')
    if not os.path.isdir(pdir):
        return {}
    agg = defaultdict(list)  # (isp, region) -> list of ema_ratio
    for fn in os.listdir(pdir):
        if not fn.endswith('.json'):
            continue
        try:
            with open(os.path.join(pdir, fn), encoding='utf-8') as f:
                prof = json.load(f)
            isp = prof.get('isp', '')
            for rname, st in (prof.get('region_weights') or {}).items():
                if st.get('ema_ratio') is not None:
                    agg[(isp, rname)].append(float(st['ema_ratio']))
        except Exception:
            continue
    return {k: round(sum(v) / len(v), 3) for k, v in agg.items() if v}


def update_node_history(prev_hist, observations):
    """滑动累计节点最近 30 轮健康度，清理超过 14 天未出现的陈旧节点。"""
    now = datetime.datetime.now(c.BJT)
    now_iso = now.strftime('%Y-%m-%d %H:%M')
    hist = {}
    for hp, rec in (prev_hist or {}).items():
        try:
            dt = datetime.datetime.strptime(rec.get('last_seen', '2000-01-01 00:00'), '%Y-%m-%d %H:%M').replace(tzinfo=c.BJT)
            if (now - dt).days <= 14:
                hist[hp] = dict(rec)
        except Exception:
            continue

    for hp, status in observations.items():
        rec = hist.get(hp) or {'runs': 0, 'live_runs': 0, 'busy_503_runs': 0, 'dead_runs': 0}
        rec['runs'] = int(rec.get('runs', 0)) + 1
        if status == 'live':
            rec['live_runs'] = int(rec.get('live_runs', 0)) + 1
        elif status == 'busy_503':
            rec['busy_503_runs'] = int(rec.get('busy_503_runs', 0)) + 1
        else:
            rec['dead_runs'] = int(rec.get('dead_runs', 0)) + 1

        # 滑动窗口上限 30 轮
        if rec['runs'] > 30:
            scale = 29.0 / rec['runs']
            rec['live_runs'] = round(rec['live_runs'] * scale, 2)
            rec['busy_503_runs'] = round(rec['busy_503_runs'] * scale, 2)
            rec['dead_runs'] = round(rec['dead_runs'] * scale, 2)
            rec['runs'] = 29

        total = max(rec['runs'], 1)
        rec['uptime_rate'] = round(rec['live_runs'] / total, 3)
        rec['busy_503_rate'] = round(rec['busy_503_runs'] / total, 3)
        rec['last_seen'] = now_iso
        rec['last_status'] = status
        hist[hp] = rec
    return hist


# ---------------- 阶段 0：并发拉取 18 区域模板与候选节点 ----------------

def load_region_data(reg_cfg, base_rows, matcher):
    host_votes = Counter()
    ch_paths = defaultdict(list)       # canonical_ch -> [(mode, addr), ...]
    ch_is_sd = {}
    seen_ch_addr = defaultdict(set)
    local_paths = {}                   # local_ch_name -> (mode, addr, is_sd)
    cctv1_refs_hd = []
    cctv1_refs_sd = []
    seen_ref_addr = set()
    prov = reg_cfg['province']

    if reg_cfg['use_local_bj_template']:
        for ch in base_rows:
            if ch['group'] == '轮播':
                continue
            ch_paths[ch['name']].append(('rtp', ch['main']))
            seen_ch_addr[ch['name']].add(ch['main'])
            if ch['name'] == 'CCTV1综合':
                for addr in (ch['main'], ch.get('alt')):
                    if addr and addr not in seen_ref_addr:
                        seen_ref_addr.add(addr)
                        cctv1_refs_hd.append(('rtp', addr))
            elif ch['name'] == 'BRTV北京卫视' and ch['main'] not in seen_ref_addr:
                seen_ref_addr.add(ch['main'])
                cctv1_refs_hd.append(('rtp', ch['main']))

    ch_group = {ch['name']: ch['group'] for ch in base_rows}
    for turl in reg_cfg['template_urls']:
        try:
            text = c.fetch_text(turl, timeout=9)
            for raw_name, u, tag_hint in c.parse_playlist(text):
                hp = urllib.parse.urlsplit(u).netloc
                if c.is_public_host(hp):
                    host_votes[hp] += 1
                rtp = c.extract_rtp_suffix(u)
                if not rtp:
                    continue
                mode, addr = rtp
                sd_flag = c.is_sd_hint(raw_name, tag_hint)
                target = matcher.match(raw_name)
                if target:
                    if target == 'CCTV1综合' and addr not in seen_ref_addr:
                        seen_ref_addr.add(addr)
                        if sd_flag:
                            cctv1_refs_sd.append((mode, addr))
                        else:
                            cctv1_refs_hd.append((mode, addr))
                    max_p = 2 if ch_group.get(target) == '4K' else 1
                    if addr not in seen_ch_addr[target]:
                        if len(ch_paths[target]) < max_p:
                            if sd_flag and ch_paths[target]:
                                continue
                            seen_ch_addr[target].add(addr)
                            ch_paths[target].append((mode, addr))
                            ch_is_sd[target] = sd_flag
                        elif max_p == 1 and ch_is_sd.get(target) and not sd_flag:
                            seen_ch_addr[target].add(addr)
                            ch_paths[target][0] = (mode, addr)
                            ch_is_sd[target] = False
                else:
                    l_name = matcher.match_local_province(raw_name, prov)
                    if l_name:
                        prev = local_paths.get(l_name)
                        if prev is None and len(local_paths) < 10:
                            local_paths[l_name] = (mode, addr, sd_flag)
                        elif prev is not None and prev[2] and not sd_flag:
                            local_paths[l_name] = (mode, addr, False)
        except Exception as e:
            print(f'[{reg_cfg["name"]}] 模板拉取失败 {turl.split("/")[-1]}: {e}', flush=True)

    for _, nurl, limit in reg_cfg['node_urls']:
        try:
            text = c.fetch_text(nurl, timeout=10)
            found = re.findall(r'(?:https?://)?([0-9a-zA-Z.-]+:\d{2,5})', text)
            added = 0
            seen = set()
            for hp in found:
                if hp in seen or not c.is_public_host(hp):
                    continue
                seen.add(hp)
                host_votes[hp] += 2
                added += 1
                if added >= limit:
                    break
        except Exception:
            pass

    ref_paths = (cctv1_refs_hd + cctv1_refs_sd)[:4]
    if not ref_paths:
        ref_paths = ch_paths.get('CCTV1综合') or ch_paths.get('BRTV北京卫视') or next(iter(ch_paths.values()), [])
        ref_paths = ref_paths[:4]

    return {
        'cfg': reg_cfg,
        'candidates': [hp for hp, _ in host_votes.most_common(10)],
        'host_votes': host_votes,
        'ch_paths': ch_paths,
        'local_paths': {k: (v[0], v[1]) for k, v in local_paths.items()},
        'ref_paths': ref_paths,
    }


# ---------------- 阶段一：节点级真拉流预筛 + 假在线拦截 ----------------

def screen_region_hosts(reg_data, min_ratio=0.30, max_hosts=2):
    name = reg_data['cfg']['name']
    ref_paths = reg_data['ref_paths']
    if not ref_paths or not reg_data['candidates']:
        return [], [], [], {}

    live_nodes = []
    tier2_nodes = []
    rejected_nodes = []
    obs = {}

    def test_one(hp):
        best_res = None
        best_mode = ref_paths[0][0]
        got_503 = False
        zero_fail = 0
        last_err = '拉流失败'
        for mode, addr in ref_paths:
            path_zero_fail = False
            for m_try in (mode, 'udp' if mode == 'rtp' else 'rtp'):
                url = f'http://{hp}/{m_try}/{addr}'
                res = c.probe_ts_stream(url, sample_bytes=786432, timeout=2.5, max_read_sec=2.4, use_ffprobe=True)
                if res['ok']:
                    if best_res is None or (res['height'] >= 1000, res['stream_br']) > (best_res['height'] >= 1000, best_res['stream_br']):
                        best_res = res
                        best_mode = m_try
                    break
                last_err = res.get('detail') or last_err
                if res['status'] == 503:
                    got_503 = True
                    break
                if res['status'] in (400, 404):
                    continue
                if res['status'] == 0:
                    path_zero_fail = True
                break
            if best_res and best_res['stream_br'] >= 5.5 and (best_res['height'] == 0 or best_res['height'] >= 1000):
                break
            if got_503 and not best_res:
                break
            if path_zero_fail and not best_res:
                zero_fail += 1
                if zero_fail >= 2:
                    break
        if best_res:
            return hp, 'live', best_mode, best_res
        if got_503:
            return hp, 'busy_503', ref_paths[0][0], {'detail': 'HTTP 503 Client limit'}
        return hp, 'dead', ref_paths[0][0], {'detail': last_err}

    dead_for_check = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for hp, kind, mode, res in pool.map(test_one, reg_data['candidates']):
            if kind == 'live':
                br = res['stream_br']
                ratio = res['ratio']
                ttfb = res['ttfb_ms']
                h = res['height']
                reasons = []
                if ttfb > 2500:
                    reasons.append(f'ttfb={ttfb}ms>2500ms')
                if not (br >= 4.0 or (br == 0 and h >= 1000)):
                    reasons.append(f'br={br:.1f}M<4.0M')
                if h > 0 and h < 1000:
                    reasons.append(f'h={h}p<1000p')
                if ratio < min_ratio:
                    reasons.append(f'ratio={ratio:.2f}<{min_ratio:.2f}')
                passed = len(reasons) == 0
                obs[hp] = 'live' if passed else 'drop'
                tag = 'PASS' if passed else 'DROP'
                q = f'{res["width"]}x{h} {res["fps"]:.0f}p {res["vcodec"]}' if h else 'no-ffprobe'
                print(
                    f'[{name}] {tag} {hp:26} | ttfb={ttfb:4}ms | spd={res["speed_mbps"]:4.1f}M | '
                    f'br={br:4.1f}M | ratio={ratio:.2f} | {q}',
                    flush=True,
                )
                if passed:
                    live_nodes.append({
                        'region': name,
                        'province': reg_data['cfg']['province'],
                        'isp': reg_data['cfg']['isp'],
                        'priority': reg_data['cfg']['priority'],
                        'host': hp,
                        'mode': mode,
                        'votes': reg_data['host_votes'][hp],
                        'ref_path': f'{mode}/{ref_paths[0][1]}',
                        **res,
                    })
                else:
                    rejected_nodes.append({
                        'region': name, 'isp': reg_data['cfg']['isp'],
                        'host': hp, 'kind': 'DROP',
                        'reason': ', '.join(reasons),
                    })
            elif kind == 'busy_503':
                obs[hp] = 'busy_503'
                tier2_nodes.append({
                    'region': name,
                    'province': reg_data['cfg']['province'],
                    'isp': reg_data['cfg']['isp'],
                    'priority': reg_data['cfg']['priority'],
                    'host': hp,
                    'mode': mode,
                    'votes': reg_data['host_votes'][hp],
                    'ref_path': f'{mode}/{ref_paths[0][1]}',
                    'detail': res.get('detail', 'HTTP 503 Client limit'),
                })
                print(f'[{name}] TIER2 {hp:25} | {res.get("detail")}', flush=True)
            else:
                obs[hp] = 'dead'
                dead_for_check.append((hp, res.get('detail', '拉流失败')))

    # 全网严打假在线：北京电信全部超时节点复核，其余区域复核前 3 个超时节点
    status_checked = 0
    for hp, last_err in dead_for_check:
        is_timeout = any(k in last_err.lower() for k in ('timed out', 'timeout', 'short'))
        check_limit = 99 if name == '北京电信' else 3
        fake_online = False
        if is_timeout and status_checked < check_limit:
            status_checked += 1
            if c.check_udpxy_status_page(hp, timeout=2.0):
                fake_online = True
                print(f'[{name}] BLOCK {hp:25} | 假在线（/status 200 但拉流无视频，已拦截）', flush=True)
        rejected_nodes.append({
            'region': name,
            'isp': reg_data['cfg']['isp'],
            'host': hp,
            'kind': 'FAKE_ONLINE' if fake_online else 'DEAD',
            'reason': '假在线（/status 200 但拉流无视频，已拦截）' if fake_online else last_err,
        })

    live_nodes.sort(key=lambda n: (-round(n['stream_br'] / 1.5), -min(n['ratio'], 1.2), n['ttfb_ms']))
    tier2_nodes.sort(key=lambda n: -n['votes'])
    return live_nodes[:max_hosts], tier2_nodes[:2], rejected_nodes, obs


# ---------------- 阶段二：跨区域频道级画质严选 ----------------

def screen_channels(base_rows, region_datasets, region_live_nodes, min_ratio=0.30, quick=False):
    quick_keep = {
        'CCTV1综合', 'CCTV2财经', 'CCTV3综艺', 'CCTV5体育', 'CCTV5+体育赛事', 'CCTV6电影', 'CCTV8电视剧', 'CCTV13新闻',
        'BRTV北京卫视', 'BRTV文艺', 'BRTV体育休闲', 'BRTV新闻',
        '湖南卫视', '浙江卫视', '江苏卫视', '东方卫视', '广东卫视', '深圳卫视', '山东卫视', '重温经典',
    }
    ch_meta = {ch['name']: ch for ch in base_rows if ch['group'] != '轮播'}
    host_sems = {}
    host_lock = threading.Lock()
    host_fail_streak = Counter()
    host_tripped = set()

    per_region_jobs = []
    for rd in region_datasets:
        rname = rd['cfg']['name']
        nodes = region_live_nodes.get(rname, [])
        if not nodes:
            continue
        primary = nodes[0]
        hp = primary['host']
        host_sems.setdefault(hp, threading.Semaphore(2))
        rjobs = []
        # 全国频道
        for ch_name, paths in rd['ch_paths'].items():
            if ch_name not in ch_meta:
                continue
            grp = ch_meta[ch_name]['group']
            if quick and grp != '4K' and ch_name not in quick_keep:
                continue
            for mode, addr in paths:
                rjobs.append((ch_name, grp, False, rd['cfg'], primary, nodes[1:], mode, addr))
        # 本省地方台（最多 8 个）
        if not quick:
            for l_name, (mode, addr) in list(rd['local_paths'].items())[:8]:
                rjobs.append((l_name, f'{rd["cfg"]["province"]}本地', True, rd['cfg'], primary, nodes[1:], mode, addr))
        if rjobs:
            per_region_jobs.append(rjobs)

    jobs = []
    max_len = max((len(rj) for rj in per_region_jobs), default=0)
    for idx in range(max_len):
        for rj in per_region_jobs:
            if idx < len(rj):
                jobs.append(rj[idx])

    print(f'\n[阶段二] 待实测三网原盘频道流共 {len(jobs)} 条（跨 {len(per_region_jobs)} 区域交错并行，每主机限并发 2），开始质检...', flush=True)

    def run_job(job):
        ch_name, grp, is_local, cfg, primary, backups, mode, addr = job
        hp = primary['host']
        with host_lock:
            if hp in host_tripped:
                return None
        sem = host_sems[hp]
        sbytes = 983040 if grp == '4K' else 458752
        max_sec = 2.6 if grp == '4K' else 1.8
        url = f'http://{hp}/{mode}/{addr}'
        with sem:
            with host_lock:
                if hp in host_tripped:
                    return None
            res = c.probe_ts_stream(url, sample_bytes=sbytes, timeout=2.5, max_read_sec=max_sec, use_ffprobe=True)
        with host_lock:
            if res['ok']:
                host_fail_streak[hp] = 0
            else:
                host_fail_streak[hp] += 1
                if host_fail_streak[hp] >= 6 and hp not in host_tripped:
                    host_tripped.add(hp)
                    print(f'[熔断] {cfg["name"]} {hp} 连续失败 6 次（{res.get("detail")}），跳过剩余', flush=True)
        if not res['ok']:
            return None
        return {
            'ch_name': ch_name,
            'group': grp,
            'is_local': is_local,
            'region': cfg['name'],
            'province': cfg['province'],
            'isp': cfg['isp'],
            'priority': cfg['priority'],
            'host': hp,
            'mode': mode,
            'addr': addr,
            'url': url,
            'backup_hosts': [bn['host'] for bn in backups],
            **res,
        }

    raw_passed = defaultdict(list)
    with ThreadPoolExecutor(max_workers=24) as pool:
        for res in pool.map(run_job, jobs):
            if not res:
                continue
            grp = res['group']
            h = res['height']
            br = res['stream_br']
            if grp == '4K':
                if c.FFPROBE_BIN:
                    if h > 0 and h < 2000:
                        continue
                    if h == 0 and br < 12.0:
                        continue
                else:
                    if br < 12.0:
                        continue
            if res['ttfb_ms'] > 3000:
                continue
            if res['ratio'] < min_ratio * 0.85:
                continue
            raw_passed[res['ch_name']].append(res)

    return raw_passed


def deduplicate_sources(ch_name, grp, cands, is_local=False, max_sources=8):
    """为 pool.json 保留每个频道多省三网高质量不重复线路（每主机最多 1 条）。"""
    if not cands:
        return []
    if grp != '4K' and not is_local:
        has_hd = any((x['height'] >= 1000) or (x['height'] == 0 and x['stream_br'] >= 4.5) for x in cands)
        if has_hd:
            cands = [x for x in cands if (x['height'] >= 900 if x['height'] > 0 else x['stream_br'] >= 4.0)]

    def sort_key(x):
        return (
            -c.quality_score(x['height'], x['fps'], x['stream_br'], x['vcodec']),
            x['priority'],
            x['ttfb_ms'],
        )

    cands = sorted(cands, key=sort_key)
    out = []
    used_urls = set()
    used_hosts = set()
    for x in cands:
        if x['url'] in used_urls or x['host'] in used_hosts:
            continue
        used_urls.add(x['url'])
        used_hosts.add(x['host'])
        out.append({
            'region': x['region'],
            'province': x['province'],
            'isp': x['isp'],
            'host': x['host'],
            'mode': x['mode'],
            'addr': x['addr'],
            'url': x['url'],
            'height': x['height'],
            'width': x['width'],
            'fps': x['fps'],
            'vcodec': x['vcodec'],
            'acodec': x['acodec'],
            'stream_br': x['stream_br'],
            'ttfb_ms': x['ttfb_ms'],
            'ratio': x['ratio'],
        })
        if len(out) >= max_sources:
            break
    return out


# ---------------- 写出 pool.json + 4 套云端列表 + STATUS.md ----------------

def build_cloud_playlist(name, base_rows, migu_rows, channel_pool, node_history, shared_isp_hints,
                         isp_filter=None, allow_fallback=False, max_per_ch=3):
    """基于 pool.json 为指定运营商策略生成云端直接可用的播放列表。"""
    uhd, regular = [], []
    ch_count = 0
    route_count = 0
    grp_ch = Counter()
    grp_rt = Counter()

    for ch in base_rows:
        if ch['group'] == '轮播':
            continue
        meta = channel_pool.get(ch['name'])
        if not meta:
            continue
        srcs = meta['sources']
        if isp_filter:
            same_isp = [s for s in srcs if s['isp'] == isp_filter]
            if same_isp:
                srcs = same_isp
            elif allow_fallback:
                srcs = srcs
            else:
                continue

        def score_s(s):
            target_isp = isp_filter or s['isp']
            hist = node_history.get(s['host'])
            sr_hint = shared_isp_hints.get((target_isp, s['region']))
            shared_st = {'ema_ratio': sr_hint} if sr_hint is not None else None
            return -c.compute_route_score(
                s['province'], s['isp'],
                height=s['height'], fps=s['fps'], bitrate_mbps=s['stream_br'], vcodec=s['vcodec'],
                target_province='北京' if ch['group'] == '北京' else '',
                target_isp=target_isp,
                shared_region_stat=shared_st,
                cloud_hist=hist,
                cloud_ttfb_ms=s['ttfb_ms'],
                cloud_ratio=s['ratio'],
            )

        ranked = sorted(srcs, key=score_s)
        chosen = ranked[:max_per_ch]
        if not chosen:
            continue
        ch_count += 1
        route_count += len(chosen)
        grp_ch[ch['group']] += 1
        grp_rt[ch['group']] += len(chosen)
        bucket = uhd if ch['group'] == '4K' else regular
        for s in chosen:
            bucket.append({
                'group': ch['group'],
                'name': ch['name'],
                'tvg': ch['tvg'],
                'logo': ch['logo'],
                'url': s['url'],
            })

    migu = []
    for ch in migu_rows:
        grp = c.MIGU_GROUP_MAP.get(ch['group'], ch['group'])
        grp_ch[grp] += 1
        grp_rt[grp] += 1
        migu.append({
            'group': grp,
            'name': ch['name'],
            'tvg': ch['name'],
            'logo': ch['logo'],
            'url': c.MIGU_URL.format(cid=ch['cid']),
        })

    entries = uhd + migu + regular
    prefix = os.path.join(c.HERE, name)
    if ch_count < 15 and os.path.exists(prefix + '.m3u'):
        print(f'[{name}] 警告：本轮通过频道过少 ({ch_count})，保留现有 {name}.m3u')
        return {'kept_old': True, 'ch_count': ch_count, 'route_count': route_count}
    total = c.write_playlist_pair(prefix, entries)
    print(f'已生成 {name}.m3u / {name}.txt：{ch_count} 台 ({route_count} 条原盘线路) + 咪咕 {len(migu)} 台 = {total} 条')
    return {
        'kept_old': False, 'ch_count': ch_count, 'route_count': route_count,
        'total': total, 'grp_ch': dict(grp_ch), 'grp_rt': dict(grp_rt),
    }


def write_status_md(pool_data, results_map, blocked_nodes, dropped_nodes, region_stats, exit_desc, min_ratio):
    now_str = pool_data['generated_at']
    fp_status = f'已启用 (`{os.path.basename(c.FFPROBE_BIN)}`)' if c.FFPROBE_BIN else '未安装（纯 Python MPEG-TS PCR）'
    lines = [
        '# 三网通用云端预筛与质检报告（STATUS）',
        '',
        f'- **最近运行时间**：`{now_str}`',
        f'- **本次检测出口**：`{exit_desc}`',
        f'- **画质检测引擎**：{fp_status}',
        f'- **实时比门槛**：`>= {min_ratio:.2f}`（并产出 `pool.json` 供本地归属地极速测速）',
        '',
        '## 1. 四套云端直连订阅总览',
        '',
        '| 列表文件 | 策略说明 | 实测频道数 | 原盘线路数 | 含咪咕总条数 |',
        '|---|---|---:|---:|---:|',
    ]
    desc_map = {
        'live': '三网融合主力（电信+联通+移动高画质聚合）',
        'live-telecom': '100% 纯电信同网 + 咪咕 45 台',
        'live-unicom': '100% 纯联通同网 + 咪咕 45 台',
        'live-mobile': '咪咕 45 台 + 移动组播 + 缺台三网兜底',
    }
    for key in ('live', 'live-telecom', 'live-unicom', 'live-mobile'):
        r = results_map.get(key, {})
        if r.get('kept_old'):
            lines.append(f'| `{key}.m3u` | {desc_map[key]} | 保留上轮 | - | - |')
        else:
            lines.append(f'| `{key}.m3u` | {desc_map[key]} | {r.get("ch_count", 0)} | {r.get("route_count", 0)} | {r.get("total", 0)} |')

    lines.extend(['', '## 2. 分运营商入选王牌节点实测数据', ''])
    for isp in ('电信', '联通', '移动'):
        nodes = [
            n for reg in pool_data['regions'].values()
            if reg['isp'] == isp
            for n in reg['live_nodes']
        ]
        lines.append(f'### {isp}（{len(nodes)} 个入选节点）')
        lines.append('')
        if not nodes:
            lines.append('> 本轮未筛选出达标节点。')
            lines.append('')
            continue
        lines.extend([
            '| 区域 | 节点前缀 | 首字节延迟 | 下载速度 | 原盘码率(PCR) | 实时比 | 基准流画质 | 云端在线率 |',
            '|---|---|---:|---:|---:|---:|---|---:|',
        ])
        for n in nodes:
            q = f'{n["width"]}x{n["height"]} {n["fps"]:.0f}p {n["vcodec"]}' if n.get('height') else 'MPEG-TS (PCR)'
            hist = pool_data['node_history'].get(n['host'], {})
            up = f'{hist.get("uptime_rate", 1.0) * 100:.0f}%'
            lines.append(
                f'| {n["region"]} | `http://{n["host"]}/{n["mode"]}/` | {n["ttfb_ms"]} ms | '
                f'{n["speed_mbps"]:.1f} M | {n["stream_br"]:.1f} M | {n["ratio"]:.2f} | {q} | {up} |'
            )
        lines.append('')

    uhd_items = [
        (name, meta['sources'][0], len(meta['sources']))
        for name, meta in pool_data['channels'].items()
        if meta['group'] == '4K' and meta['sources']
    ]
    if uhd_items:
        lines.extend([
            '## 3. 4K 分组云端实测画质（第 1 主线路）',
            '',
            '| 频道 | 区域 | 运营商 | 实测画质 | 原盘码率 | 延迟 | 活源数 |',
            '|---|---|---|---|---:|---:|---:|',
        ])
        for name, s, cnt in uhd_items:
            q = f'{s["width"]}x{s["height"]} {s["fps"]:.0f}p {s["vcodec"]}' if s.get('height') else '4K TS'
            lines.append(f'| {name} | {s["region"]} | {s["isp"]} | {q} | {s["stream_br"]:.1f} M | {s["ttfb_ms"]} ms | {cnt} |')
        lines.append('')

    fake_list = [b for b in blocked_nodes if b['kind'] == 'FAKE_ONLINE']
    lines.extend([
        '## 4. 假在线与失效节点自动拦截记录',
        '',
        '严禁任何仅 `/status` 返回 200 但实际拉不出 MPEG-TS 视频流的“假在线”节点进入 `pool.json` 或任何订阅列表。',
        '',
    ])
    if fake_list:
        lines.extend([
            f'### 已拦截的“假在线”节点（共 {len(fake_list)} 个）',
            '',
            '| 区域 | 节点 | 实测原因 |',
            '|---|---|---|',
        ])
        for b in fake_list:
            lines.append(f'| {b["region"]} | `{b["host"]}` | {b["reason"]} |')
        lines.append('')
    else:
        lines.append('> 本轮未发现新增 `/status` 假在线节点。')
        lines.append('')

    if dropped_nodes:
        lines.extend([
            f'### 画质/速度未达标淘汰节点（共 {len(dropped_nodes)} 个，展示前 25 条）',
            '',
            '| 区域 | 节点 | 淘汰原因 |',
            '|---|---|---|',
        ])
        for d in dropped_nodes[:25]:
            lines.append(f'| {d["region"]} | `{d["host"]}` | {d["reason"]} |')
        lines.append('')

    lines.extend([
        '### 18 区域初筛汇总',
        '',
        '| 区域 | 运营商 | 候选 | 通过 | 503 满载 | 拦截/失效 | 本省地方台 |',
        '|---|---|---:|---:|---:|---:|---:|',
    ])
    for reg in c.REGIONS:
        rn = reg['name']
        st = region_stats.get(rn, {})
        lines.append(
            f'| {rn} | {reg["isp"]} | {st.get("candidates", 0)} | {st.get("live", 0)} | '
            f'{st.get("busy_503", 0)} | {st.get("rejected", 0)} | {st.get("local_ch", 0)} |'
        )

    c.write_text_lf(os.path.join(c.HERE, 'STATUS.md'), lines)
    print('已更新 STATUS.md')


# ---------------- 主流程 ----------------

def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')

    ap = argparse.ArgumentParser(description='三网通用云端预筛排雷引擎（产出 pool.json + 4 套订阅列表）')
    ap.add_argument('--min-ratio', type=float, default=0.30, help='最小实时比，云端跨洋默认 0.30')
    ap.add_argument('--max-hosts-per-region', type=int, default=2, help='每区域最多入选活节点数，默认 2')
    ap.add_argument('--isp', choices=('all', 'telecom', 'unicom', 'mobile'), default='all', help='仅探测指定运营商')
    ap.add_argument('--sync-migu', action='store_true', help='同步 zhanlala/migu-iptv 最新咪咕频道表')
    ap.add_argument('--quick', action='store_true', help='快速冒烟模式（仅测核心频道，不扫本省地方台）')
    args = ap.parse_args()

    _, _, exit_desc = c.detect_exit_info()
    print('云端检测出口：', exit_desc, flush=True)
    print('画质检测引擎：', f'ffprobe ({c.FFPROBE_BIN}) + PCR' if c.FFPROBE_BIN else '纯 Python MPEG-TS PCR', flush=True)

    if args.sync_migu:
        c.sync_migu_channels()

    base_rows = c.load_base_channels()
    migu_rows = c.load_migu_channels()
    matcher = c.UniversalChannelMatcher(base_rows)
    prev_pool = load_prev_pool(os.path.join(c.HERE, 'pool.json'))
    shared_isp_hints = load_shared_profiles()

    isp_map = {'telecom': '电信', 'unicom': '联通', 'mobile': '移动'}
    active_regs = [r for r in c.REGIONS if args.isp == 'all' or r['isp'] == isp_map[args.isp]]

    print(f'\n[阶段 0] 并发拉取 {len(active_regs)} 个三网区域模板与候选节点...', flush=True)
    with ThreadPoolExecutor(max_workers=8) as pool:
        region_datasets = list(pool.map(lambda r: load_region_data(r, base_rows, matcher), active_regs))

    print(f'\n[阶段一] 并发对 {len(active_regs)} 个区域执行真拉流预筛与假在线拦截...', flush=True)
    region_live_nodes = {}
    region_tier2 = {}
    region_stats = {}
    blocked_nodes = []
    dropped_nodes = []
    all_obs = {}

    def screen_one_region(rd):
        return rd['cfg'], screen_region_hosts(rd, min_ratio=args.min_ratio, max_hosts=args.max_hosts_per_region)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for cfg, (live_n, t2_n, rej_n, obs) in pool.map(screen_one_region, region_datasets):
            rn = cfg['name']
            region_live_nodes[rn] = live_n
            region_tier2[rn] = t2_n
            all_obs.update(obs)
            for x in rej_n:
                if x['kind'] == 'DROP':
                    dropped_nodes.append(x)
                else:
                    blocked_nodes.append(x)
            region_stats[rn] = {
                'candidates': sum(1 for r in region_datasets if r['cfg']['name'] == rn and r['candidates']) and len(next(r['candidates'] for r in region_datasets if r['cfg']['name'] == rn)),
                'live': len(live_n),
                'busy_503': len(t2_n),
                'rejected': len(rej_n),
                'local_ch': 0,
            }

    node_history = update_node_history(prev_pool.get('node_history'), all_obs)

    raw_passed = screen_channels(base_rows, region_datasets, region_live_nodes, min_ratio=args.min_ratio, quick=args.quick)

    channel_pool = {}
    ch_meta = {ch['name']: ch for ch in base_rows if ch['group'] != '轮播'}
    for ch in base_rows:
        if ch['group'] == '轮播':
            continue
        cands = raw_passed.get(ch['name'])
        if not cands:
            continue
        srcs = deduplicate_sources(ch['name'], ch['group'], cands, is_local=False, max_sources=8)
        if srcs:
            channel_pool[ch['name']] = {
                'group': ch['group'],
                'tvg': ch['tvg'],
                'logo': ch['logo'],
                'is_local': False,
                'province': '北京' if ch['group'] == '北京' else '',
                'sources': srcs,
            }

    # 补充通过质检的各省地方台
    local_count_by_reg = Counter()
    for ch_name, cands in raw_passed.items():
        if ch_name in ch_meta or not cands:
            continue
        sample = cands[0]
        srcs = deduplicate_sources(ch_name, sample['group'], cands, is_local=True, max_sources=3)
        if srcs:
            channel_pool[ch_name] = {
                'group': sample['group'],
                'tvg': ch_name,
                'logo': '',
                'is_local': True,
                'province': sample['province'],
                'sources': srcs,
            }
            local_count_by_reg[sample['region']] += 1
    for rn, cnt in local_count_by_reg.items():
        if rn in region_stats:
            region_stats[rn]['local_ch'] = cnt

    regions_out = {}
    for cfg in active_regs:
        rn = cfg['name']
        regions_out[rn] = {
            'province': cfg['province'],
            'isp': cfg['isp'],
            'live_nodes': region_live_nodes.get(rn, []),
            'tier2_503_nodes': region_tier2.get(rn, []),
        }

    now_str = datetime.datetime.now(c.BJT).strftime('%Y-%m-%d %H:%M:%S CST (UTC+8)')
    pool_data = {
        'schema_version': 1,
        'generated_at': now_str,
        'ffprobe_enabled': bool(c.FFPROBE_BIN),
        'min_ratio': args.min_ratio,
        'regions': regions_out,
        'channels': channel_pool,
        'migu_channels': [
            {
                'group': c.MIGU_GROUP_MAP.get(m['group'], m['group']),
                'name': m['name'],
                'cid': m['cid'],
                'logo': m['logo'],
                'url': c.MIGU_URL.format(cid=m['cid']),
            }
            for m in migu_rows
        ],
        'node_history': node_history,
        'blocked_nodes': [b for b in blocked_nodes if b['kind'] == 'FAKE_ONLINE'],
    }

    pool_path = os.path.join(c.HERE, 'pool.json')
    with open(pool_path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(pool_data, f, ensure_ascii=False, indent=2)
    print(f'\n已生成 pool.json：{len(channel_pool)} 个频道，{sum(len(r["live_nodes"]) for r in regions_out.values())} 个活节点，{len(pool_data["blocked_nodes"])} 个拦截假在线节点')

    results_map = {
        'live': build_cloud_playlist('live', base_rows, migu_rows, channel_pool, node_history, shared_isp_hints, isp_filter=None, allow_fallback=True, max_per_ch=3),
        'live-telecom': build_cloud_playlist('live-telecom', base_rows, migu_rows, channel_pool, node_history, shared_isp_hints, isp_filter='电信', allow_fallback=False, max_per_ch=3),
        'live-unicom': build_cloud_playlist('live-unicom', base_rows, migu_rows, channel_pool, node_history, shared_isp_hints, isp_filter='联通', allow_fallback=False, max_per_ch=3),
        'live-mobile': build_cloud_playlist('live-mobile', base_rows, migu_rows, channel_pool, node_history, shared_isp_hints, isp_filter='移动', allow_fallback=True, max_per_ch=3),
    }

    write_status_md(pool_data, results_map, blocked_nodes, dropped_nodes, region_stats, exit_desc, args.min_ratio)


if __name__ == '__main__':
    main()
