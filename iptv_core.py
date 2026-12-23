#!/usr/bin/env python3
"""三网通用 IPTV 智能质检与权重引擎核心共享模块（纯 Python 3 标准库 + 可选 ffprobe）。

覆盖三层架构的共享能力：
  - 18 大三网主力区域池注册表（电信 8 省 + 联通 8 省 + 移动 2 省）
  - 31 省地理邻省关系表与出口省/运营商自动识别
  - 通用频道归一化 + 本省地方台动态识别
  - 真实 MPEG-TS PCR 码率解析 + 离线 ffprobe 分辨率/帧率校验
  - EMA 指数移动平均权重更新与综合打分公式（归属地 > 画质 > 本地速度 > 稳定率）
  - 标准 M3U / TXT 写出器（统一 LF 行尾 + 双 EPG）
"""
import datetime
import json
import os
import re
import shutil
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
UA = 'okhttp/4.12.0'
BJT = datetime.timezone(datetime.timedelta(hours=8))
FFPROBE_BIN = shutil.which('ffprobe')

EPG_URL = 'https://epg.112114.xyz/pp.xml.gz,http://epg.51zmt.top:8000/e.xml.gz'
MIGU_URL = 'http://gslbserv.itv.cmvideo.cn/{cid}/1.m3u8?channel-id=FifastbLive&Contentid={cid}&livemode=1&stbId=1'
MIGU_RAW_URL = 'https://raw.githubusercontent.com/zhanlala/migu-iptv/main/channels.txt'
MIGU_GROUP_MAP = {'咪咕赛事': '赛事'}
GROUP_ORDER = ('4K', '咪咕', '赛事', '央视', '北京', '卫视', '特色')

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE

REPO_SLUG = 'zhanlala/china-iptv-smart'
POOL_MIRRORS = [
    f'https://edgeone.gh-proxy.org/https://raw.githubusercontent.com/{REPO_SLUG}/main/pool.json',
    f'https://gh-proxy.org/https://raw.githubusercontent.com/{REPO_SLUG}/main/pool.json',
    f'https://raw.githubusercontent.com/{REPO_SLUG}/main/pool.json',
]
PROFILE_MIRRORS = [
    f'https://edgeone.gh-proxy.org/https://raw.githubusercontent.com/{REPO_SLUG}/main/profiles/{{name}}.json',
    f'https://gh-proxy.org/https://raw.githubusercontent.com/{REPO_SLUG}/main/profiles/{{name}}.json',
    f'https://raw.githubusercontent.com/{REPO_SLUG}/main/profiles/{{name}}.json',
]

# ---------------- 18 个三网主力区域注册表 ----------------

def _q(text):
    return urllib.parse.quote(text)


def _make_region(name, province, isp, priority, use_local_bj=False,
                 wind_tpl=True, q101_tpl=True, xcpab_tpl=True,
                 wind_ip=True, q101_ip=True, xcpab_ip=True,
                 q101_tpl_first=False, extra_nodes=None, node_limit=8):
    qn = _q(name)
    tpl_urls = []
    if not use_local_bj:
        if q101_tpl_first and q101_tpl:
            tpl_urls.append(f'https://raw.githubusercontent.com/q1017673817/iptvz/main/txt/{qn}.txt')
        if wind_tpl:
            tpl_urls.append(f'https://raw.githubusercontent.com/Wind5170/IPTV/main/output/limited/{qn}.m3u')
        if not q101_tpl_first and q101_tpl:
            tpl_urls.append(f'https://raw.githubusercontent.com/q1017673817/iptvz/main/txt/{qn}.txt')
        if xcpab_tpl:
            tpl_urls.append(f'https://raw.githubusercontent.com/xcpab/iptvzu/main/txt/{qn}.txt')

    node_urls = []
    if wind_ip:
        node_urls.append(('Wind5170/precise', f'https://raw.githubusercontent.com/Wind5170/IPTV/main/ip/{qn}_ip_precise.txt', node_limit))
    if q101_ip:
        node_urls.append(('q1017673817/ip', f'https://raw.githubusercontent.com/q1017673817/iptvz/main/ip/{qn}_ip.txt', node_limit))
    if xcpab_ip:
        node_urls.append(('xcpab/good', f'https://raw.githubusercontent.com/xcpab/iptvzu/main/ip/good_{qn}_ip.txt', node_limit))
    if extra_nodes:
        node_urls.extend(extra_nodes)

    return {
        'name': name,
        'province': province,
        'isp': isp,
        'priority': priority,
        'use_local_bj_template': use_local_bj,
        'template_urls': tpl_urls,
        'node_urls': node_urls,
    }


REGIONS = [
    # 电信 8 省
    _make_region(
        '北京电信', '北京', '电信', 0, use_local_bj=True, node_limit=10,
        extra_nodes=[
            ('Wind5170/limited', f'https://raw.githubusercontent.com/Wind5170/IPTV/main/output/limited/{_q("北京电信")}.m3u', 10),
            ('adminouyang/udpxy', f'https://raw.githubusercontent.com/adminouyang/231006/main/py/udpxy/output/{_q("北京电信")}.m3u', 10),
            ('Wind5170/pool', f'https://raw.githubusercontent.com/Wind5170/IPTV/main/ip/{_q("北京电信")}_ip.txt', 12),
        ],
    ),
    _make_region('河北电信', '河北', '电信', 1),
    _make_region('上海电信', '上海', '电信', 2),
    _make_region('江苏电信', '江苏', '电信', 3, wind_ip=False, q101_tpl_first=True),
    _make_region('浙江电信', '浙江', '电信', 4, q101_tpl_first=True),
    _make_region('广东电信', '广东', '电信', 5),
    _make_region('四川电信', '四川', '电信', 6),
    _make_region('安徽电信', '安徽', '电信', 7),
    # 联通 8 省
    _make_region('北京联通', '北京', '联通', 10, node_limit=10),
    _make_region('天津联通', '天津', '联通', 11),
    _make_region('河北联通', '河北', '联通', 12),
    _make_region('山东联通', '山东', '联通', 13),
    _make_region('河南联通', '河南', '联通', 14),
    _make_region('山西联通', '山西', '联通', 15),
    _make_region('辽宁联通', '辽宁', '联通', 16),
    _make_region('重庆联通', '重庆', '联通', 17),
    # 移动 2 省（q1017673817/txt 无移动模板，仅用 Wind5170 与 xcpab）
    _make_region('广东移动', '广东', '移动', 20, q101_tpl=False),
    _make_region('四川移动', '四川', '移动', 21, q101_tpl=False),
]

REGION_BY_NAME = {r['name']: r for r in REGIONS}

# ---------------- 31 省地理邻省关系 ----------------

PROVINCES = (
    '北京', '天津', '河北', '山西', '内蒙古',
    '辽宁', '吉林', '黑龙江',
    '上海', '江苏', '浙江', '安徽', '福建', '江西', '山东',
    '河南', '湖北', '湖南', '广东', '广西', '海南',
    '重庆', '四川', '贵州', '云南', '西藏',
    '陕西', '甘肃', '青海', '宁夏', '新疆',
)

PROVINCE_NEIGHBORS = {
    '北京': {'天津', '河北', '山西', '内蒙古', '山东', '辽宁'},
    '天津': {'北京', '河北', '山东', '辽宁'},
    '河北': {'北京', '天津', '山西', '内蒙古', '辽宁', '山东', '河南'},
    '山西': {'河北', '内蒙古', '陕西', '河南', '北京'},
    '内蒙古': {'黑龙江', '吉林', '辽宁', '河北', '山西', '陕西', '宁夏', '甘肃', '北京'},
    '辽宁': {'吉林', '河北', '内蒙古', '天津', '北京', '山东'},
    '吉林': {'黑龙江', '辽宁', '内蒙古'},
    '黑龙江': {'吉林', '内蒙古'},
    '上海': {'江苏', '浙江', '安徽'},
    '江苏': {'上海', '浙江', '安徽', '山东'},
    '浙江': {'上海', '江苏', '安徽', '江西', '福建'},
    '安徽': {'江苏', '浙江', '江西', '湖北', '河南', '山东', '上海'},
    '福建': {'浙江', '江西', '广东'},
    '江西': {'浙江', '安徽', '湖北', '湖南', '广东', '福建'},
    '山东': {'河北', '河南', '安徽', '江苏', '天津', '北京', '辽宁'},
    '河南': {'河北', '山西', '陕西', '湖北', '安徽', '山东'},
    '湖北': {'河南', '陕西', '重庆', '湖南', '江西', '安徽'},
    '湖南': {'湖北', '重庆', '贵州', '广西', '广东', '江西'},
    '广东': {'福建', '江西', '湖南', '广西', '海南'},
    '广西': {'广东', '湖南', '贵州', '云南', '海南'},
    '海南': {'广东', '广西'},
    '重庆': {'四川', '陕西', '湖北', '湖南', '贵州'},
    '四川': {'重庆', '陕西', '甘肃', '青海', '西藏', '云南', '贵州'},
    '贵州': {'四川', '重庆', '湖南', '广西', '云南'},
    '云南': {'四川', '贵州', '广西', '西藏'},
    '西藏': {'新疆', '青海', '四川', '云南'},
    '陕西': {'内蒙古', '山西', '河南', '湖北', '重庆', '四川', '甘肃', '宁夏'},
    '甘肃': {'内蒙古', '宁夏', '陕西', '四川', '青海', '新疆'},
    '青海': {'新疆', '甘肃', '四川', '西藏'},
    '宁夏': {'内蒙古', '陕西', '甘肃'},
    '新疆': {'甘肃', '青海', '西藏'},
}

ISP_ALIASES = {
    'telecom': '电信', 'ct': '电信', 'ctcc': '电信', 'chinatelecom': '电信', '电信': '电信',
    'unicom': '联通', 'cu': '联通', 'cucc': '联通', 'chinaunicom': '联通', '联通': '联通',
    'mobile': '移动', 'cm': '移动', 'cmcc': '移动', 'chinamobile': '移动', '移动': '移动',
}


def normalize_isp(isp_str):
    if not isp_str:
        return ''
    s = str(isp_str).strip().lower()
    if s in ISP_ALIASES:
        return ISP_ALIASES[s]
    for k, v in (('电信', '电信'), ('联通', '联通'), ('移动', '移动'), ('telecom', '电信'), ('unicom', '联通'), ('mobile', '移动')):
        if k in s:
            return v
    return ''


def normalize_province(prov_str):
    if not prov_str:
        return ''
    s = str(prov_str).strip().replace('省', '').replace('市', '').replace('自治区', '').replace('壮族', '').replace('回族', '').replace('维吾尔', '')
    for p in PROVINCES:
        if p in s:
            return p
    return ''


def parse_province_isp(text):
    """从 myip.ipip.net 或 cip.cc 文本解析 (province, isp)。"""
    if not text:
        return '', ''
    prov = normalize_province(text)
    isp = normalize_isp(text)
    if not isp:
        low = text.lower()
        if 'chinatelecom' in low or 'chinanet' in low or 'telecom' in low:
            isp = '电信'
        elif 'chinaunicom' in low or 'cncgroup' in low or 'unicom' in low:
            isp = '联通'
        elif 'chinamobile' in low or 'cmnet' in low or 'mobile' in low:
            isp = '移动'
    return prov, isp


# ---------------- HTTP 工具 ----------------

def make_opener(http_proxy=None):
    if http_proxy:
        ph = urllib.request.ProxyHandler({'http': http_proxy, 'https': http_proxy})
    else:
        ph = urllib.request.ProxyHandler({})
    return urllib.request.build_opener(ph, urllib.request.HTTPSHandler(context=SSL_CTX))


def fetch_text(url, timeout=10, http_proxy=None):
    opener = make_opener(http_proxy)
    req = urllib.request.Request(url, headers={'User-Agent': 'curl/8.0'})
    with opener.open(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'replace')


def detect_exit_info(http_proxy=None):
    """识别当前出口 (province, isp, desc)。仅用于内存识别，严禁将 IP 写入任何脱敏档案。"""
    opener = make_opener(http_proxy)
    for url in ('https://myip.ipip.net', 'http://cip.cc'):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'curl/8.0'})
            txt = opener.open(req, timeout=5).read().decode('utf-8', 'replace').strip()
            line = ' | '.join(x.strip() for x in txt.splitlines()[:3] if x.strip())
            prov, isp = parse_province_isp(txt)
            if prov or isp:
                return prov, isp, line[:120]
            if line:
                return '', '', line[:120]
        except Exception:
            continue
    return '', '', '云端/未知出口'


# ---------------- 主机与播放列表解析 ----------------

def is_public_host(host_port):
    if ':' not in host_port:
        return False
    host, port_s = host_port.rsplit(':', 1)
    host = host.strip().lower()
    if not port_s.isdigit() or not (1 <= int(port_s) <= 65535):
        return False
    if not host or '.' not in host or host in ('localhost', 'ipipip'):
        return False
    if host.startswith(('10.', '127.', '192.168.', '225.', '239.', '233.', '238.', '224.', '0.', '169.254.')):
        return False
    if re.match(r'^172\.(1[6-9]|2\d|3[01])\.', host):
        return False
    if re.match(r'^[\d.]+$', host):
        parts = host.split('.')
        if len(parts) != 4 or any(not p.isdigit() or int(p) > 255 for p in parts):
            return False
    return True


def parse_playlist(text):
    """解析 M3U 或 TXT 播放列表，保留 $tag（如 $1080p/$576p/$4K），返回 [(raw_name, url, tag_hint), ...]。"""
    items = []
    cur_name = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith('#EXTINF'):
            cur_name = line.split(',', 1)[-1].strip()
        elif line.startswith('#'):
            continue
        elif line.startswith(('http://', 'https://')):
            if cur_name:
                if '$' in line:
                    u, tag = line.split('$', 1)
                else:
                    u, tag = line, ''
                items.append((cur_name, u.strip(), tag.strip().lower()))
                cur_name = None
        elif ',' in line and not line.endswith(',#genre#'):
            name, rest = line.split(',', 1)
            rest = rest.strip()
            if '$' in rest:
                u, tag = rest.split('$', 1)
            else:
                u, tag = rest, ''
            u = u.strip()
            if u.startswith(('http://', 'https://')):
                items.append((name.strip(), u, tag.strip().lower()))
    return items


def extract_rtp_suffix(url):
    """提取 /rtp/x.x.x.x:port 或 /udp/x.x.x.x:port 中的 (mode, addr)。"""
    m = re.search(r'/(rtp|udp)/(\d{1,3}(?:\.\d{1,3}){3}:\d{2,5})', url)
    if not m:
        return None
    return m.group(1), m.group(2)


def is_sd_hint(raw_name, tag_hint=''):
    if tag_hint and any(k in tag_hint for k in ('576p', '480p', '360p', 'sd', '标清')):
        return True
    return bool(re.search(r'(?:标清|\bSD\b|576p|480p)', raw_name, flags=re.I))


def is_hd_hint(raw_name, tag_hint=''):
    if tag_hint and any(k in tag_hint for k in ('4k', '2160p', '1080p', '50fps', '50p', 'hdr', 'hd', '高清')):
        return True
    return bool(re.search(r'(?:高清|\bHD\b|1080p|2160p|4K|50p|50fps)', raw_name, flags=re.I))


# ---------------- 基础频道表加载 ----------------

def load_base_channels(path=None):
    p = path or os.path.join(HERE, 'channels_base.txt')
    rows = []
    with open(p, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            parts = [x.strip() for x in line.split('|')]
            if len(parts) < 5:
                continue
            grp, name, tvg, main_addr, alt_addr = parts[:5]
            logo = parts[5] if len(parts) >= 6 else ''
            rows.append({
                'group': grp,
                'name': name,
                'tvg': tvg,
                'main': main_addr,
                'alt': alt_addr,
                'logo': logo,
            })
    return rows


def load_migu_channels(path=None):
    p = path or os.path.join(HERE, 'migu_channels.txt')
    rows = []
    if not os.path.exists(p):
        return rows
    with open(p, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            parts = [x.strip() for x in line.split('|')]
            if len(parts) < 3:
                continue
            rows.append({
                'group': parts[0],
                'name': parts[1],
                'cid': parts[2],
                'logo': parts[3] if len(parts) >= 4 else '',
            })
    return rows


def sync_migu_channels():
    target = os.path.join(HERE, 'migu_channels.txt')
    try:
        txt = fetch_text(MIGU_RAW_URL, timeout=12)
        lines = [l.rstrip() for l in txt.splitlines() if l.strip()]
        if len(lines) >= 20:
            write_text_lf(target, lines)
            print(f'[migu] 已同步 {len(lines)} 行 -> migu_channels.txt', flush=True)
            return True
    except Exception as e:
        print(f'[migu] 同步失败，保留现有文件: {e}', flush=True)
    return False


# ---------------- 通用频道匹配器（全国 + 动态本省地方台） ----------------

def clean_raw_name(name):
    s = name.strip()
    s = s.replace('⁺', '+').replace('＋', '+').replace('－', '-').replace('—', '-')
    s = re.sub(
        r'[\[\(（【][^\]\)）】]*(?:1080p|720p|576p|480p|50fps|50p|25p|hd|sd|高清|标清|超清|hdr|sdr|ac3|ipv4|ipv6|测试|备|线路\d*)[^\]\)）】]*[\]\)）】]',
        '',
        s,
        flags=re.I,
    )
    s = re.sub(r'\s+', '', s)
    return s


# 明显属于非正常直播/杂项台的排除词
LOCAL_EXCLUDE_RE = re.compile(r'购物|导视|测试|轮播|点播|画中画|回看|专区|宣传|试播|频道导视|营业厅|商城|互动|理财|彩票')
# 常见省份广电特征前缀（用于本省地方台动态识别）
PROVINCE_LOCAL_HINTS = {
    '上海': ('东方影视', '都市频道', '新闻综合', '哈哈炫动', '五星体育', '第一财经', '纪实人文', '上海'),
    '广东': ('珠江', '广东', '深圳', '广州', '南方', '岭南', '大湾区', '经济科教', '嘉佳'),
    '江苏': ('江苏', '南京', '荔枝', '优漫'),
    '浙江': ('浙江', '杭州', '钱江', '民生休闲', '教科影视', '之江'),
    '安徽': ('安徽', '合肥', '经视'),
    '河北': ('河北', '石家庄', '农民频道'),
    '四川': ('四川', '成都', '峨眉', '康巴', '妇女儿童'),
    '山东': ('山东', '齐鲁', '济南', '青岛', '农科', '生活频道', '综艺频道', '体育休闲'),
    '河南': ('河南', '郑州', '大象', '民生频道', '都市频道', '梨园'),
    '山西': ('山西', '太原', '黄河'),
    '辽宁': ('辽宁', '沈阳', '大连', '北方'),
    '天津': ('天津', '天视'),
    '重庆': ('重庆', '汽摩', '巴渝'),
}


class UniversalChannelMatcher:
    def __init__(self, base_rows):
        self.by_name = {}
        self.rows_order = []
        for ch in base_rows:
            if ch['group'] == '轮播':
                continue
            self.by_name[ch['name']] = ch
            self.rows_order.append(ch)

        self.uhd_map = {
            'cctv4k': 'CCTV4K超高清(50P)',
            '北京卫视4k': '北京卫视4K(50P/AC3)',
            '求索纪录4k': '求索纪录4K(50P/AC3)',
            '求索记录4k': '求索纪录4K(50P/AC3)',
            '湖南卫视4k': '湖南卫视4K',
            '浙江卫视4k': '浙江卫视4K',
            '江苏卫视4k': '江苏卫视4K',
            '东方卫视4k': '东方卫视4K',
            '广东卫视4k': '广东卫视4K(50P)',
            '深圳卫视4k': '深圳卫视4K(50P)',
            '山东卫视4k': '山东卫视4K',
            '四川卫视4k': '四川卫视4K',
            '天津卫视4k': '天津卫视4K',
            '辽宁卫视4k': '辽宁卫视4K',
            '重庆卫视4k': '重庆卫视4K',
            '江西卫视4k': '江西卫视4K',
            '贵州卫视4k': '贵州卫视4K',
            '北京iptv4k': '北京IPTV4K超清',
            '爱上4k': '爱上4K',
            '华数爱上4k': '爱上4K',
            '华数爱上4k电影': '爱上4K',
        }

        self.cctv_num = {}
        for ch in self.rows_order:
            if ch['group'] == '央视':
                m = re.match(r'^CCTV(\d+)(?!\+)', ch['name'])
                if m and ch['name'] not in ('CCTV4欧洲', 'CCTV4美洲'):
                    self.cctv_num[int(m.group(1))] = ch['name']

        self.weishi = {ch['name']: ch['name'] for ch in self.rows_order if ch['group'] == '卫视'}

        self.aliases = {
            '北京卫视': 'BRTV北京卫视', 'brtv北京卫视': 'BRTV北京卫视', 'btv北京卫视': 'BRTV北京卫视', 'btv1': 'BRTV北京卫视',
            '北京文艺': 'BRTV文艺', 'brtv文艺': 'BRTV文艺', 'btv文艺': 'BRTV文艺',
            '北京纪实科教': 'BRTV纪实科教', 'brtv纪实科教': 'BRTV纪实科教', 'btv纪实科教': 'BRTV纪实科教', '北京冬奥纪实': 'BRTV纪实科教', '北京纪实': 'BRTV纪实科教',
            '北京影视': 'BRTV影视', 'brtv影视': 'BRTV影视', 'btv影视': 'BRTV影视',
            '北京财经': 'BRTV财经', 'brtv财经': 'BRTV财经', 'btv财经': 'BRTV财经',
            '北京体育休闲': 'BRTV体育休闲', 'brtv体育休闲': 'BRTV体育休闲', 'btv体育休闲': 'BRTV体育休闲', '北京体育': 'BRTV体育休闲',
            '北京生活': 'BRTV生活', 'brtv生活': 'BRTV生活', 'btv生活': 'BRTV生活',
            '卡酷少儿': 'BRTV卡酷少儿', '北京卡酷少儿': 'BRTV卡酷少儿', 'brtv卡酷少儿': 'BRTV卡酷少儿', 'btv卡酷少儿': 'BRTV卡酷少儿', '卡酷动画': 'BRTV卡酷少儿',
            '北京新闻': 'BRTV新闻', 'brtv新闻': 'BRTV新闻', 'btv新闻': 'BRTV新闻',
            '北京国际': 'BTV国际频道', 'btv国际': 'BTV国际频道', 'btv国际频道': 'BTV国际频道', 'brtv国际': 'BTV国际频道',
            '房山电视台': '房山电视台', '房山综合': '房山电视台', '朝阳融媒': '朝阳融媒', '密云电视台': '密云电视台', '密云综合': '密云电视台',
            '门头沟': '门头沟', '门头沟综合': '门头沟', '通州融媒': '通州融媒', '通州综合': '通州融媒', '平谷': '平谷', '平谷综合': '平谷',
            '延庆电视台': '延庆电视台', '延庆综合': '延庆电视台',
            'cetv1': 'CETV1', 'cetv-1': 'CETV1', '中国教育1台': 'CETV1', '中国教育1': 'CETV1', '中国教育一套': 'CETV1',
            'cetv2': 'CETV2', 'cetv-2': 'CETV2', '中国教育2台': 'CETV2', '中国教育2': 'CETV2',
            'cetv4': 'CETV4', 'cetv-4': 'CETV4', '中国教育4台': 'CETV4', '中国教育4': 'CETV4',
            'cgtn': 'CGTN英语', 'cgtn英语': 'CGTN英语', 'cgtn纪录': 'CGTN英文纪录', 'cgtn英文纪录': 'CGTN英文纪录',
            'cgtn西语': 'CGTN西班牙语', 'cgtn西班牙语': 'CGTN西班牙语', 'cgtn法语': 'CGTN法语',
            'cgtn阿语': 'CGTN阿拉伯语', 'cgtn阿拉伯语': 'CGTN阿拉伯语', 'cgtn俄语': 'CGTN俄语',
            '重温经典': '重温经典', '金鹰纪实': '金鹰纪实', '四海钓鱼': '四海钓鱼', '中国天气': '中国天气',
            '中国交通': '中国交通', '证券服务': '证券服务', '证券资讯': '证券服务', 'chc动作电影': 'CHC动作电影',
            '环球旅游': '环球旅游', '金鹰卡通': '金鹰卡通', '嘉佳卡通': '嘉佳卡通',
            '山东教育': '山东教育卫视', '山东教育卫视': '山东教育卫视',
            '睛彩竞技': '睛彩竞技(组播)', '睛彩篮球': '睛彩篮球(组播)', '睛彩青少': '睛彩青少(组播)', '睛彩广场舞': '睛彩广场舞(组播)',
            '北京iptv淘baby': '北京IPTV淘BABY', '北京淘baby': '北京IPTV淘BABY',
            '北京iptv淘剧场': '北京IPTV淘剧场', '北京淘剧场': '北京IPTV淘剧场',
            '北京iptv淘电影': '北京IPTV淘电影', '北京淘电影': '北京IPTV淘电影',
            '北京iptv淘娱乐': '北京IPTV淘娱乐', '北京淘娱乐': '北京IPTV淘娱乐',
            '北京iptv萌宠tv': '北京IPTV萌宠TV', '北京萌宠tv': '北京IPTV萌宠TV',
        }

    def match(self, raw_name):
        s = clean_raw_name(raw_name)
        sl = s.lower()
        if not sl:
            return None
        if 'kaku' in sl and 'brtv' in sl:
            return 'BRTV卡酷少儿'
        if '4k' in sl:
            s_4k = re.sub(r'超高清|超清|高清|超|hdr|sdr|50p|25p|ac3|-', '', sl)
            for k, target in self.uhd_map.items():
                if s_4k == k:
                    return target
            if s_4k.startswith('cctv4k'):
                return 'CCTV4K超高清(50P)'
            if '北京卫视4k' in s_4k:
                return '北京卫视4K(50P/AC3)'
            if '爱上4k' in s_4k:
                return '爱上4K'
            if '北京iptv4k' in s_4k:
                return '北京IPTV4K超清'
            return None
        if 'cctv' in sl:
            if 'cctv5+' in sl or 'cctv-5+' in sl or 'cctv5plus' in sl:
                return 'CCTV5+体育赛事'
            if ('欧洲' in s or 'eu' in sl) and '4' in sl:
                return 'CCTV4欧洲'
            if ('美洲' in s or 'am' in sl) and '4' in sl:
                return 'CCTV4美洲'
            m = re.match(r'^cctv-?(\d{1,2})(?!\d|\+|k)', sl)
            if m:
                num = int(m.group(1))
                if num in self.cctv_num:
                    return self.cctv_num[num]
            return None
        s_trim = re.sub(r'(?:hd|sd|高清|标清|超清)$', '', sl)
        for cand in (sl, s_trim, re.sub(r'频道$', '', s_trim)):
            if cand in self.aliases:
                return self.aliases[cand]
        s_no_pd = re.sub(r'频道$', '', s_trim)
        for ws in self.weishi:
            if s_trim == ws.lower() or s_no_pd == ws.lower():
                return ws
        return None

    def match_local_province(self, raw_name, province):
        """识别未命中全国表的本省地方台，返回清洗后的频道名或 None。"""
        if not province or province == '北京':
            return None
        s = clean_raw_name(raw_name)
        s = re.sub(r'(?:HD|SD|高清|标清|超清)$', '', s, flags=re.I)
        if not s or len(s) < 3 or len(s) > 12:
            return None
        if LOCAL_EXCLUDE_RE.search(s):
            return None
        sl = s.lower()
        if any(k in sl for k in ('cctv', 'cgtn', 'cetv', '4k', '8k', '卫视', 'brtv', 'btv', 'iptv', 'newtv', 'ihot', 'chc')):
            return None
        hints = PROVINCE_LOCAL_HINTS.get(province, (province,))
        if any(s.startswith(h) for h in hints):
            return s
        return None


# ---------------- MPEG-TS PCR 精确码率 + 离线 ffprobe ----------------

def parse_ts_pcr_bitrate(data):
    """纯 Python 解析 MPEG-TS PCR 27MHz 时间戳，计算真实原盘码率（Mbps）。"""
    pcrs = {}
    n = len(data)
    i = 0
    while i + 376 <= n and not (data[i] == 0x47 and data[i + 188] == 0x47):
        i += 1
    while i + 188 <= n:
        if data[i] != 0x47:
            i += 1
            continue
        pid = ((data[i + 1] & 0x1F) << 8) | data[i + 2]
        afc = (data[i + 3] >> 4) & 0x03
        if afc in (2, 3):
            afl = data[i + 4]
            if afl >= 7 and (data[i + 5] & 0x10):
                b0, b1, b2, b3, b4, b5 = data[i + 6:i + 12]
                base = (b0 << 25) | (b1 << 17) | (b2 << 9) | (b3 << 1) | (b4 >> 7)
                ext = ((b4 & 0x01) << 8) | b5
                sec = (base * 300 + ext) / 27000000.0
                pcrs.setdefault(pid, []).append((i, sec))
        i += 188
    best_br = 0.0
    for pts in pcrs.values():
        if len(pts) >= 2:
            dt = pts[-1][1] - pts[0][1]
            dbytes = pts[-1][0] - pts[0][0]
            if 0.04 < dt < 30.0 and dbytes > 0:
                best_br = max(best_br, dbytes * 8 / dt / 1e6)
    return best_br


def parse_fps(rate_str):
    if not rate_str or rate_str in ('0/0', 'N/A'):
        return 0.0
    try:
        if '/' in rate_str:
            a, b_val = rate_str.split('/', 1)
            bv = float(b_val)
            return float(a) / bv if bv > 0 else 0.0
        return float(rate_str)
    except ValueError:
        return 0.0


def ffprobe_bytes(data):
    """对内存中的 TS 样本离线执行 ffprobe（零额外流量）。"""
    if not FFPROBE_BIN or len(data) < 65536:
        return {}
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.ts', delete=False) as tf:
            tf.write(data)
            tmp_path = tf.name
        r = subprocess.run(
            [
                FFPROBE_BIN, '-v', 'quiet', '-print_format', 'json',
                '-show_streams', '-show_format',
                '-analyzeduration', '2000000', '-probesize', str(len(data)),
                tmp_path,
            ],
            capture_output=True, text=True, timeout=4,
        )
        if r.returncode != 0 or not r.stdout.strip():
            return {}
        info = json.loads(r.stdout)
        out = {'width': 0, 'height': 0, 'fps': 0.0, 'vcodec': '', 'acodec': '', 'fmt_br_mbps': 0.0}
        fmt_br = info.get('format', {}).get('bit_rate')
        if fmt_br and str(fmt_br).isdigit():
            out['fmt_br_mbps'] = int(fmt_br) / 1e6
        for st in info.get('streams', []):
            ct = st.get('codec_type')
            if ct == 'video' and out['height'] == 0:
                out['width'] = int(st.get('width') or 0)
                out['height'] = int(st.get('height') or 0)
                fps = parse_fps(st.get('avg_frame_rate')) or parse_fps(st.get('r_frame_rate'))
                out['fps'] = fps if 10.0 <= fps <= 120.0 else 0.0
                out['vcodec'] = (st.get('codec_name') or '').lower()
            elif ct == 'audio' and not out['acodec']:
                out['acodec'] = (st.get('codec_name') or '').lower()
        return out
    except Exception:
        return {}
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def probe_ts_stream(url, sample_bytes=524288, timeout=2.8, max_read_sec=2.0, use_ffprobe=True, http_proxy=None):
    """拉取真实 MPEG-TS 样本，带无条件读取时间上限与同步字节校验。"""
    opener = make_opener(http_proxy)
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers={'User-Agent': UA})
        with opener.open(req, timeout=timeout) as r:
            ttfb_ms = int((time.time() - t0) * 1000)
            if r.status != 200:
                return {'ok': False, 'status': r.status, 'ttfb_ms': ttfb_ms, 'detail': f'http {r.status}'}
            t1 = time.time()
            chunks = []
            got = 0
            read_fn = getattr(r, 'read1', r.read)
            while got < sample_bytes:
                if time.time() - t1 > max_read_sec:
                    break
                buf = read_fn(min(16384, sample_bytes - got))
                if not buf:
                    break
                chunks.append(buf)
                got += len(buf)
            dt = max(time.time() - t1, 0.001)
            data = b''.join(chunks)

        if len(data) < 65536:
            return {'ok': False, 'status': 200, 'ttfb_ms': ttfb_ms, 'detail': f'short {len(data)}B'}

        sync_ok = False
        idx = data.find(b'G', 0, 512)
        while idx != -1 and idx + 188 < len(data):
            if data[idx + 188:idx + 189] == b'G':
                sync_ok = True
                break
            idx = data.find(b'G', idx + 1, 512)
        if not sync_ok:
            return {'ok': False, 'status': 200, 'ttfb_ms': ttfb_ms, 'detail': 'not mpeg-ts'}

        speed_mbps = len(data) * 8 / 1e6 / dt
        pcr_br = parse_ts_pcr_bitrate(data)
        fp = ffprobe_bytes(data) if use_ffprobe else {}
        stream_br = pcr_br if pcr_br > 0.3 else fp.get('fmt_br_mbps', 0.0)
        ratio = (speed_mbps / stream_br) if stream_br > 0.3 else 1.0

        return {
            'ok': True,
            'status': 200,
            'ttfb_ms': ttfb_ms,
            'speed_mbps': round(speed_mbps, 2),
            'stream_br': round(stream_br, 2),
            'ratio': round(ratio, 2),
            'bytes': len(data),
            'width': fp.get('width', 0),
            'height': fp.get('height', 0),
            'fps': round(fp.get('fps', 0.0), 1),
            'vcodec': fp.get('vcodec', ''),
            'acodec': fp.get('acodec', ''),
            'detail': 'ok',
        }
    except urllib.error.HTTPError as he:
        return {'ok': False, 'status': he.code, 'ttfb_ms': int((time.time() - t0) * 1000), 'detail': f'http {he.code}'}
    except Exception as e:
        return {'ok': False, 'status': 0, 'ttfb_ms': int((time.time() - t0) * 1000), 'detail': str(e)[:48]}


def check_udpxy_status_page(host_port, timeout=2.0, http_proxy=None):
    try:
        opener = make_opener(http_proxy)
        req = urllib.request.Request(f'http://{host_port}/status', headers={'User-Agent': UA})
        with opener.open(req, timeout=timeout) as r:
            body = r.read(4096).decode('utf-8', 'ignore').lower()
            return r.status == 200 and ('udpxy' in body or 'multi stream daemon' in body)
    except Exception:
        return False


# ---------------- 第 3 层：EMA 权重与综合打分引擎 ----------------

def update_ema(prev, val, alpha=0.35):
    if prev is None:
        return round(float(val), 3)
    return round(alpha * float(val) + (1.0 - alpha) * float(prev), 3)


def update_stat_entry(entry, ok, ttfb_ms=None, speed_mbps=None, ratio=None, alpha=0.35):
    """更新单个节点或区域的 EMA 历史统计记录。"""
    rec = dict(entry) if entry else {
        'ok_count': 0,
        'fail_count': 0,
        'ema_ttfb_ms': None,
        'ema_speed_mbps': None,
        'ema_ratio': None,
        'ok_rate': 0.5,
    }
    if ok:
        rec['ok_count'] = int(rec.get('ok_count', 0)) + 1
        if ttfb_ms is not None:
            rec['ema_ttfb_ms'] = round(update_ema(rec.get('ema_ttfb_ms'), ttfb_ms, alpha), 1)
        if speed_mbps is not None:
            rec['ema_speed_mbps'] = round(update_ema(rec.get('ema_speed_mbps'), speed_mbps, alpha), 2)
        if ratio is not None:
            rec['ema_ratio'] = round(update_ema(rec.get('ema_ratio'), min(ratio, 2.0), alpha), 2)
    else:
        rec['fail_count'] = int(rec.get('fail_count', 0)) + 1
    total = rec['ok_count'] + rec['fail_count']
    rec['ok_rate'] = round(rec['ok_count'] / total, 3) if total > 0 else 0.5
    rec['last_seen'] = datetime.datetime.now(BJT).strftime('%Y-%m-%d %H:%M')
    return rec


def affinity_score(src_province, src_isp, target_province, target_isp, is_local_ch=False):
    """计算归属地亲和权重分（0–45，本地省台异网额外加分以保本地台可见）。"""
    same_prov = bool(target_province and src_province == target_province)
    same_isp = bool(target_isp and src_isp == target_isp)
    is_neighbor = bool(target_province and src_province in PROVINCE_NEIGHBORS.get(target_province, set()))

    if same_prov and same_isp:
        return 45.0
    if is_neighbor and same_isp:
        return 34.0
    if same_isp:
        return 26.0
    if same_prov:
        return 30.0 if is_local_ch else 18.0
    if is_neighbor:
        return 10.0
    return 4.0


def quality_score(height=0, fps=0.0, bitrate_mbps=0.0, vcodec=''):
    """客观画质分（0–30）：4K 50P > 4K > 1080p 50P > 1080p + 码率平滑加分。"""
    h = int(height or 0)
    f = float(fps or 0.0)
    br = float(bitrate_mbps or 0.0)
    if h >= 2000:
        base = 22.0 if f >= 45 else 19.0
    elif h >= 1000:
        base = 15.0 if f >= 45 else 12.0
    elif h >= 700:
        base = 6.0
    elif br >= 14.0:
        base = 18.0
    elif br >= 6.5:
        base = 13.0
    elif br >= 4.0:
        base = 10.0
    else:
        base = 4.0
    br_bonus = min(br / 4.5, 6.0)
    codec_bonus = 2.0 if vcodec in ('hevc', 'h265', 'avs2', 'avs3') and h >= 2000 else 0.0
    return round(base + br_bonus + codec_bonus, 2)


def compute_route_score(
    src_province, src_isp,
    height=0, fps=0.0, bitrate_mbps=0.0, vcodec='',
    target_province='', target_isp='',
    live_probe=None,
    local_node_stat=None,
    local_region_stat=None,
    shared_region_stat=None,
    cloud_hist=None,
    cloud_ttfb_ms=1000,
    cloud_ratio=0.8,
    is_local_ch=False,
    same_isp_bonus_only=False,
):
    """三层综合排序权重打分：归属地亲和 + 客观画质 + 本地/历史速度 + 云端稳定率。"""
    aff = affinity_score(src_province, src_isp, target_province, target_isp, is_local_ch=is_local_ch)
    qual = quality_score(height, fps, bitrate_mbps, vcodec)

    # 速度与实时比分（-25 ~ +20）：本轮本地实测 > 本地 EMA > 同地区共享 profile > 云端冷启动
    spd_score = 0.0
    if live_probe is not None:
        if live_probe.get('ok'):
            r = float(live_probe.get('ratio', 1.0))
            t = int(live_probe.get('ttfb_ms', 500))
            if r >= 0.90:
                spd_score = 15.0
            elif r >= 0.70:
                spd_score = 10.0
            elif r >= 0.45:
                spd_score = 2.0
            else:
                spd_score = -10.0
            spd_score += max(0.0, (1200.0 - t) / 240.0)  # 最多 +5 分
        else:
            # 本轮失败（可能是偶发抖动）：若历史长期稳定则温和降权，否则大幅降权
            prev_ok = (local_node_stat or {}).get('ok_rate', 0.0)
            spd_score = -12.0 if prev_ok >= 0.7 else -24.0
    elif local_node_stat and local_node_stat.get('ema_ratio') is not None:
        r = float(local_node_stat['ema_ratio'])
        t = float(local_node_stat.get('ema_ttfb_ms') or 600)
        spd_score = max(-10.0, min(14.0, (r - 0.5) * 20.0)) + max(0.0, (1000.0 - t) / 250.0)
    elif local_region_stat and local_region_stat.get('ema_ratio') is not None:
        r = float(local_region_stat['ema_ratio'])
        spd_score = max(-6.0, min(10.0, (r - 0.5) * 14.0))
    elif shared_region_stat and shared_region_stat.get('ema_ratio') is not None:
        r = float(shared_region_stat['ema_ratio'])
        t = float(shared_region_stat.get('ema_ttfb_ms') or 800)
        spd_score = max(-5.0, min(9.0, (r - 0.5) * 12.0)) + max(0.0, (1000.0 - t) / 350.0)
    else:
        spd_score = max(0.0, min(6.0, cloud_ratio * 5.0)) + max(0.0, (1500.0 - cloud_ttfb_ms) / 500.0)

    # 稳定率分（-10 ~ +10）
    stab = 0.0
    if cloud_hist:
        uptime = float(cloud_hist.get('uptime_rate', 0.5))
        busy_rate = float(cloud_hist.get('busy_503_rate', 0.0))
        stab += (uptime - 0.4) * 10.0 - busy_rate * 6.0
    if local_node_stat and (local_node_stat.get('ok_count', 0) + local_node_stat.get('fail_count', 0)) >= 2:
        stab += (float(local_node_stat.get('ok_rate', 0.5)) - 0.5) * 8.0
    stab = max(-10.0, min(10.0, stab))

    return round(aff + qual + spd_score + stab, 2)


# ---------------- 写出工具 ----------------

def write_text_lf(path, lines):
    content = '\n'.join(lines) + '\n'
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(content)


def write_playlist_pair(path_prefix, entries):
    m3u = [f'#EXTM3U x-tvg-url="{EPG_URL}"']
    txt, cur_group = [], None
    for item in entries:
        attrs = [f'tvg-name="{item.get("tvg") or item["name"]}"']
        if item.get('logo'):
            attrs.append(f'tvg-logo="{item["logo"]}"')
        attrs.append(f'group-title="{item["group"]}"')
        m3u.append(f'#EXTINF:-1 {" ".join(attrs)},{item["name"]}')
        m3u.append(item['url'])
        if item['group'] != cur_group:
            cur_group = item['group']
            txt.append(f'{cur_group},#genre#')
        txt.append(f'{item["name"]},{item["url"]}')
    write_text_lf(path_prefix + '.m3u', m3u)
    write_text_lf(path_prefix + '.txt', txt)
    return len(entries)
