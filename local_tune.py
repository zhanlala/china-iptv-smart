#!/usr/bin/env python3
"""第 2 & 3 层：本地轻量归属地定制 + EMA 历史权重与脱敏档案共享工具。

特点：
  - 纯 Python 3 标准库，免 ffprobe、免代理、免登录 GitHub
  - 秒拉云端排完雷的 pool.json，只测活节点真实连接速度（通常 10~25 秒完成）
  - 自动识别本地出口省+运营商：归属地 IPTV 绝对优先 > 画质 > 本地连接速度 > 历史稳定率
  - 自动维护本地 weights.json（按 省-运营商 EMA 平滑权重）并支持多级兜底
  - 支持 --export-profile 导出零个人 IP 脱敏权重档案，--submit-profile 共享至 GitHub
  - 支持 --serve 8090 开启极简局域网 HTTP 订阅服务（电视直接订阅 http://本机IP:8090/live.m3u）
"""
import argparse
import datetime
import functools
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import iptv_core as c


# ---------------- pool.json & 权重档案读写 ----------------

def fetch_pool(pool_file=None, http_proxy=None):
    if pool_file:
        with open(pool_file, encoding='utf-8') as f:
            return json.load(f), pool_file
    last_err = None
    for url in c.POOL_MIRRORS:
        try:
            t0 = time.time()
            txt = c.fetch_text(url, timeout=12, http_proxy=http_proxy)
            data = json.loads(txt)
            if data.get('channels') and data.get('regions'):
                print(f'已拉取云端 pool.json（{int((time.time() - t0) * 1000)} ms）：{url.split("/")[2]}', flush=True)
                return data, url
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f'无法拉取云端 pool.json：{last_err}')


def fetch_shared_profile(province, isp, http_proxy=None):
    if not province or not isp:
        return {}
    key = f'{province}-{isp}'
    local_p = os.path.join(c.HERE, 'profiles', f'{key}.json')
    if os.path.exists(local_p):
        try:
            with open(local_p, encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    qkey = urllib.parse.quote(key)
    for tmpl in c.PROFILE_MIRRORS:
        try:
            txt = c.fetch_text(tmpl.format(name=qkey), timeout=5, http_proxy=http_proxy)
            return json.loads(txt)
        except Exception:
            continue
    return {}


def load_weights(path):
    if not os.path.exists(path):
        return {'schema_version': 1, 'profiles': {}}
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'schema_version': 1, 'profiles': {}}


def save_weights(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ---------------- 极速本地活节点测速 ----------------

def probe_live_nodes_local(pool_data, target_prov, target_isp, http_proxy=None):
    """仅对云端已验活节点 + 本省同网 503 满载节点发起轻量化本地测速。"""
    tasks = []
    seen_hosts = set()
    for rname, reg in pool_data.get('regions', {}).items():
        prov = reg.get('province', '')
        isp = reg.get('isp', '')
        for n in reg.get('live_nodes', []):
            hp = n['host']
            if hp in seen_hosts:
                continue
            seen_hosts.add(hp)
            tasks.append((rname, prov, isp, n, False))
        # 本省同网 503 节点也顺便测一次（可能非晚高峰已空闲复活）
        if prov == target_prov and isp == target_isp:
            for n in reg.get('tier2_503_nodes', []):
                hp = n['host']
                if hp in seen_hosts:
                    continue
                seen_hosts.add(hp)
                tasks.append((rname, prov, isp, n, True))

    if not tasks:
        return {}

    print(f'[本地测速] 仅探测云端已验活节点 {len(tasks)} 个（跳过全部死源与假在线），预计 10~25 秒...', flush=True)
    t0 = time.time()

    def run_one(item):
        rname, prov, isp, node, is_t2 = item
        ref_path = node.get('ref_path') or ''
        if not ref_path:
            return None
        url = f'http://{node["host"]}/{ref_path}'
        res = c.probe_ts_stream(
            url, sample_bytes=524288, timeout=3.0, max_read_sec=2.0,
            use_ffprobe=False, http_proxy=http_proxy,
        )
        # 计算相对云端原盘码率的本地实时比
        cloud_br = float(node.get('stream_br') or res.get('stream_br') or 8.0)
        if res['ok'] and cloud_br > 0.3:
            res['ratio'] = round(res['speed_mbps'] / cloud_br, 2)
        return node['host'], {
            'region': rname,
            'province': prov,
            'isp': isp,
            'is_t2': is_t2,
            'cloud_br': cloud_br,
            **res,
        }

    results = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        for pair in pool.map(run_one, tasks):
            if pair:
                hp, info = pair
                results[hp] = info
    ok_cnt = sum(1 for v in results.values() if v.get('ok'))
    print(f'[本地测速] 完成，耗时 {time.time() - t0:.1f}s：{ok_cnt}/{len(results)} 个节点本地直连可播', flush=True)
    return results


# ---------------- 脱敏权重导出与共享 ----------------

def build_desensitized_profile(province, isp, prof_state):
    """生成严格零个人 IP、零主机名、零路径的脱敏地区权重档案。"""
    node_out = {}
    for hp, st in sorted((prof_state.get('node_weights') or {}).items()):
        node_out[hp] = {
            'ok_count': int(st.get('ok_count', 0)),
            'fail_count': int(st.get('fail_count', 0)),
            'ema_ttfb_ms': st.get('ema_ttfb_ms'),
            'ema_speed_mbps': st.get('ema_speed_mbps'),
            'ema_ratio': st.get('ema_ratio'),
            'ok_rate': st.get('ok_rate'),
        }
    reg_out = {}
    for rn, st in sorted((prof_state.get('region_weights') or {}).items()):
        reg_out[rn] = {
            'ok_count': int(st.get('ok_count', 0)),
            'fail_count': int(st.get('fail_count', 0)),
            'ema_ttfb_ms': st.get('ema_ttfb_ms'),
            'ema_speed_mbps': st.get('ema_speed_mbps'),
            'ema_ratio': st.get('ema_ratio'),
            'ok_rate': st.get('ok_rate'),
        }
    return {
        'schema_version': 1,
        'province': province,
        'isp': isp,
        'updated_at': datetime.datetime.now(c.BJT).strftime('%Y-%m-%d %H:%M CST'),
        'sample_runs': int(prof_state.get('sample_runs', 0)),
        'region_weights': reg_out,
        'node_weights': node_out,
    }


def export_profile_file(province, isp, prof_state, out_path=None):
    target = out_path or os.path.join(c.HERE, 'profiles', f'{province}-{isp}.json')
    data = build_desensitized_profile(province, isp, prof_state)
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    with open(target, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f'[导出权重] 已生成脱敏档案（不含任何个人 IP/路径）：{target}', flush=True)
    return target


def submit_profile(profile_path, province, isp):
    gh = shutil.which('gh')
    upload_url = f'https://github.com/{c.REPO_SLUG}/upload/main/profiles'
    if not gh:
        print(f'[共享提示] 未检测到 gh CLI，可直接在浏览器打开以下地址拖拽上传 {os.path.basename(profile_path)}：')
        print(f'           {upload_url}')
        return False
    chk = subprocess.run([gh, 'auth', 'status'], capture_output=True, text=True)
    if chk.returncode != 0:
        print(f'[共享提示] gh CLI 尚未登录，可直接在浏览器打开以下地址上传 {os.path.basename(profile_path)}：')
        print(f'           {upload_url}')
        return False
    print(f'[共享提示] 检测到 gh 已登录。如需发起 PR 贡献 {province}-{isp} 权重档案，可执行：')
    print(f'  git checkout -b profile-{province}-{isp} && git add "{profile_path}" && git commit -m "data: update {province}-{isp} profile" && gh pr create --fill')
    return True


# ---------------- 局域网 HTTP 订阅服务 ----------------

def get_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('223.5.5.5', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return '127.0.0.1'


def serve_playlist_dir(serve_dir, port):
    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path in ('/', '/live.m3u', '/my-live.m3u'):
                self.path = '/my-live.m3u'
            elif path in ('/live.txt', '/my-live.txt'):
                self.path = '/my-live.txt'
            elif path == '/status':
                body = json.dumps({'ok': True, 'dir': os.path.basename(serve_dir)}, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            return super().do_GET()

        def log_message(self, fmt, *args):
            print(f'[LAN] {self.address_string()} {fmt % args}', flush=True)

    lan_ip = get_lan_ip()
    handler = functools.partial(Handler, directory=serve_dir)
    srv = http.server.ThreadingHTTPServer(('0.0.0.0', port), handler)
    print(f'\n[局域网服务] 已启动（按 Ctrl+C 退出），电视/播放器直接填入：')
    print(f'  M3U：http://{lan_ip}:{port}/live.m3u')
    print(f'  TXT：http://{lan_ip}:{port}/live.txt')
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\n[局域网服务] 已停止')


# ---------------- 专属播放列表组装 ----------------

def build_custom_playlist(pool_data, target_prov, target_isp, probe_results, prof_state, shared_prof,
                          max_per_ch=3, same_isp_only=False, no_migu=False):
    node_hist = pool_data.get('node_history') or {}
    local_nw = prof_state.get('node_weights') or {}
    local_rw = prof_state.get('region_weights') or {}
    shared_rw = (shared_prof or {}).get('region_weights') or {}

    channels = pool_data.get('channels') or {}
    group_buckets = defaultdict(list)
    used_stats = {'channels': 0, 'routes': 0, 'same_prov': 0, 'same_isp': 0, 'fallback': 0}

    for ch_name, meta in channels.items():
        grp = meta['group']
        is_local = bool(meta.get('is_local'))
        ch_prov = meta.get('province', '')

        # 动态地方台只保留用户归属省的本省频道（北京用户保留 `北京`，其他省保留 `XX本地`）
        if is_local and ch_prov != target_prov:
            continue

        srcs = meta.get('sources') or []
        if same_isp_only and not is_local:
            filtered = [s for s in srcs if s['isp'] == target_isp]
            if not filtered:
                continue
            srcs = filtered

        scored = []
        for s in srcs:
            hp = s['host']
            score = c.compute_route_score(
                s['province'], s['isp'],
                height=s.get('height', 0),
                fps=s.get('fps', 0.0),
                bitrate_mbps=s.get('stream_br', 0.0),
                vcodec=s.get('vcodec', ''),
                target_province=target_prov,
                target_isp=target_isp,
                live_probe=probe_results.get(hp),
                local_node_stat=local_nw.get(hp),
                local_region_stat=local_rw.get(s['region']),
                shared_region_stat=shared_rw.get(s['region']),
                cloud_hist=node_hist.get(hp),
                cloud_ttfb_ms=s.get('ttfb_ms', 1000),
                cloud_ratio=s.get('ratio', 0.8),
                is_local_ch=is_local or (grp == '北京' and target_prov == '北京'),
            )
            scored.append((score, s))

        scored.sort(key=lambda x: -x[0])
        chosen = [s for _, s in scored[:max_per_ch]]
        if not chosen:
            continue

        used_stats['channels'] += 1
        used_stats['routes'] += len(chosen)
        s0 = chosen[0]
        if s0['province'] == target_prov and s0['isp'] == target_isp:
            used_stats['same_prov'] += 1
        elif s0['isp'] == target_isp:
            used_stats['same_isp'] += 1
        else:
            used_stats['fallback'] += 1

        out_grp = grp
        for s in chosen:
            group_buckets[out_grp].append({
                'group': out_grp,
                'name': ch_name,
                'tvg': meta.get('tvg') or ch_name,
                'logo': meta.get('logo') or '',
                'url': s['url'],
            })

    if not no_migu:
        for m in pool_data.get('migu_channels') or []:
            grp = m['group']
            group_buckets[grp].append({
                'group': grp,
                'name': m['name'],
                'tvg': m['name'],
                'logo': m.get('logo') or '',
                'url': m['url'],
            })

    # 统一分组顺序：4K -> 咪咕 -> 赛事 -> 央视 -> 本省本地 -> 北京 -> 卫视 -> 特色
    entries = []
    local_grp_name = f'{target_prov}本地' if target_prov and target_prov != '北京' else None
    order = ['4K', '咪咕', '赛事', '央视']
    if local_grp_name:
        order.append(local_grp_name)
    order.extend(['北京', '卫视', '特色'])
    for g in order:
        if g in group_buckets:
            entries.extend(group_buckets[g])
    return entries, used_stats


# ---------------- 主流程 ----------------

def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')

    ap = argparse.ArgumentParser(description='本地轻量归属地测速 + 历史权重定制工具（免 ffprobe / 免代理 / 免登 GitHub）')
    ap.add_argument('--pool-file', default=None, help='使用本地 pool.json 文件路径（默认自动从国内直连拉取）')
    ap.add_argument('--province', default=None, help='手动指定归属省份，如 北京 / 上海 / 山东 / 广东')
    ap.add_argument('--isp', default=None, help='手动指定运营商：电信 / 联通 / 移动（或 telecom/unicom/mobile）')
    ap.add_argument('--weights', default=os.path.join(c.HERE, 'weights.json'), help='本地历史权重文件路径')
    ap.add_argument('-o', '--output', default=os.path.join(c.HERE, 'output', 'my-live'), help='输出文件前缀（自动加 .m3u/.txt）')
    ap.add_argument('--max-per-channel', type=int, default=3, help='每频道最多保留线路数，默认 3')
    ap.add_argument('--same-isp-only', action='store_true', help='仅保留与本地相同运营商的线路')
    ap.add_argument('--no-migu', action='store_true', help='不含咪咕 45 台')
    ap.add_argument('--skip-probe', action='store_true', help='跳过本地实时测速，仅用历史/共享/云端权重排序')
    ap.add_argument('--http-proxy', default=None, help='可选 HTTP 代理')
    ap.add_argument('--export-profile', nargs='?', const='AUTO', default=None, help='导出脱敏地区权重档案 JSON（不含个人 IP）')
    ap.add_argument('--submit-profile', action='store_true', help='导出并给出/执行共享提交指引')
    ap.add_argument('--serve', nargs='?', type=int, const=8090, default=None, help='生成后开启局域网 HTTP 服务（默认端口 8090）')
    args = ap.parse_args()

    # 1. 拉取云端预筛池
    pool_data, _ = fetch_pool(pool_file=args.pool_file, http_proxy=args.http_proxy)
    print(f'云端预筛时间：{pool_data.get("generated_at")} | 频道池：{len(pool_data.get("channels", {}))} 台 | 已拦截假在线：{len(pool_data.get("blocked_nodes", []))} 个', flush=True)

    # 2. 识别本地归属地（绝不将出口 IP 写入 weights 或 profile）
    det_prov, det_isp, det_desc = c.detect_exit_info(http_proxy=args.http_proxy)
    target_prov = c.normalize_province(args.province) if args.province else det_prov
    target_isp = c.normalize_isp(args.isp) if args.isp else det_isp
    if not target_prov:
        target_prov = '北京'
    if not target_isp:
        target_isp = '电信'
    print(f'目标网络归属：{target_prov} - {target_isp}（来源：{"手动指定" if (args.province or args.isp) else "自动识别"} | {det_desc}）', flush=True)

    # 3. 加载本地权重 & 共享先验档案
    prof_key = f'{target_prov}-{target_isp}'
    weights_db = load_weights(args.weights)
    prof_state = weights_db.setdefault('profiles', {}).setdefault(prof_key, {
        'sample_runs': 0,
        'region_weights': {},
        'node_weights': {},
    })
    shared_prof = fetch_shared_profile(target_prov, target_isp, http_proxy=args.http_proxy)
    if shared_prof:
        print(f'已加载 {prof_key} 共享地区先验权重（累计 {shared_prof.get("sample_runs", 0)} 次样本）', flush=True)

    # 4. 极速本地活节点测速并 EMA 更新权重
    probe_results = {}
    if not args.skip_probe:
        probe_results = probe_live_nodes_local(pool_data, target_prov, target_isp, http_proxy=args.http_proxy)
        prof_state['sample_runs'] = int(prof_state.get('sample_runs', 0)) + 1
        nw = prof_state.setdefault('node_weights', {})
        rw = prof_state.setdefault('region_weights', {})
        reg_agg = defaultdict(list)
        for hp, info in probe_results.items():
            ok = bool(info.get('ok'))
            nw[hp] = c.update_stat_entry(
                nw.get(hp), ok,
                ttfb_ms=info.get('ttfb_ms') if ok else None,
                speed_mbps=info.get('speed_mbps') if ok else None,
                ratio=info.get('ratio') if ok else None,
            )
            reg_agg[info['region']].append((ok, info.get('ttfb_ms'), info.get('speed_mbps'), info.get('ratio')))
        for rn, items in reg_agg.items():
            oks = [x for x in items if x[0]]
            if oks:
                avg_t = sum(x[1] for x in oks) / len(oks)
                avg_s = sum(x[2] for x in oks) / len(oks)
                avg_r = sum(x[3] for x in oks) / len(oks)
                rw[rn] = c.update_stat_entry(rw.get(rn), True, avg_t, avg_s, avg_r)
            else:
                rw[rn] = c.update_stat_entry(rw.get(rn), False)
        save_weights(args.weights, weights_db)
        print(f'已更新本地历史权重库：{args.weights}（档案 {prof_key}，累计第 {prof_state["sample_runs"]} 次测速）', flush=True)

        # 打印 Top 8 本地测速最佳节点
        ranked_nodes = sorted(
            [(hp, info) for hp, info in probe_results.items() if info.get('ok')],
            key=lambda kv: (
                -c.affinity_score(kv[1]['province'], kv[1]['isp'], target_prov, target_isp),
                -min(kv[1].get('ratio', 0), 1.5),
                kv[1].get('ttfb_ms', 9999),
            ),
        )
        if ranked_nodes:
            print('\n本地实测 Top 节点（归属地优先 + 实时比 + 低延迟）：')
            for hp, info in ranked_nodes[:8]:
                print(f'  {info["region"]:<6} {hp:<26} | {info["ttfb_ms"]:4d}ms | {info["speed_mbps"]:5.1f}M | 实时比 {info["ratio"]:.2f}')

    # 5. 生成专属 M3U / TXT
    entries, st = build_custom_playlist(
        pool_data, target_prov, target_isp, probe_results, prof_state, shared_prof,
        max_per_ch=args.max_per_channel,
        same_isp_only=args.same_isp_only,
        no_migu=args.no_migu,
    )
    total = c.write_playlist_pair(args.output, entries)
    print(f'\n已生成专属列表：{args.output}.m3u / {args.output}.txt（共 {total} 条）')
    print(
        f'主线路归属分布：{st["channels"]} 个运营商频道（本省同网置顶 {st["same_prov"]} / '
        f'全国同网 {st["same_isp"]} / 异网兜底 {st["fallback"]}）'
    )

    # 6. 脱敏权重导出/共享
    if args.export_profile is not None or args.submit_profile:
        out_p = None if (args.export_profile in (None, 'AUTO')) else args.export_profile
        prof_path = export_profile_file(target_prov, target_isp, prof_state, out_path=out_p)
        if args.submit_profile:
            submit_profile(prof_path, target_prov, target_isp)

    # 7. 可选局域网订阅服务
    if args.serve is not None:
        serve_playlist_dir(os.path.dirname(os.path.abspath(args.output)), args.serve)


if __name__ == '__main__':
    main()
