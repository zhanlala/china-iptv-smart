# China IPTV Smart（三网通用智能质检与本地归属地加权引擎）

采用**「云端预筛排雷 → 本地极速定制 → 历史权重库与三级兜底」**三层闭环架构，覆盖 **电信 8 省 + 联通 8 省 + 移动 2 省（共 18 个区域池）+ 咪咕 45 台**：

```text
① 云端预筛排雷 (cloud_probe.py · GitHub Actions 每日 3 次)
   └─ 真拉 MPEG-TS 视频流 + PCR 码率 + ffprobe 分辨率/帧率，全面拦截 /status 假在线与假 4K
   └─ 产出 pool.json（活源 + 客观画质 + 云端多轮在线率/503 率 + 拦截记录）与 4 套即用订阅

② 本地轻量定制 (local_tune.py · 纯 Python 标准库 / 免 ffprobe / 免登 GitHub / 10~25 秒)
   └─ 国内直连秒拉云端 pool.json，绝不浪费时间测死源
   └─ 自动识别本地归属省与运营商：本省同网 > 邻省同网 > 远省同网 > 异网兜底

③ 跨地区历史权重库与三级兜底 (weights.json + profiles/<省>-<运营商>.json)
   └─ 按 省-运营商 用 EMA 指数移动平均记录连接速度、延迟、实时比与成功率
   └─ 支持一键导出零个人 IP 脱敏档案回传 GitHub，供同省同网用户冷启动共享权重
```

---

## 一、开箱即用：四套云端直连订阅地址（每日自动更新）

不想在本地跑脚本？直接复制对应宽带的链接填入播放器（TVBox / 影视仓 / Televizo / TiviMate / Kodi 等）即可：

| 列表 | 适用网络 | 国内直连（EdgeOne，推荐） | 国内直连（gh-proxy） |
|---|---|---|---|
| **`live.m3u`** | **全网融合主力**（画质最优/容错最高） | `https://edgeone.gh-proxy.org/https://raw.githubusercontent.com/zhanlala/china-iptv-smart/main/live.m3u` | `https://gh-proxy.org/https://raw.githubusercontent.com/zhanlala/china-iptv-smart/main/live.m3u` |
| **`live-telecom.m3u`** | **纯电信宽带**（8 省电信同网 + 咪咕） | `https://edgeone.gh-proxy.org/https://raw.githubusercontent.com/zhanlala/china-iptv-smart/main/live-telecom.m3u` | `https://gh-proxy.org/https://raw.githubusercontent.com/zhanlala/china-iptv-smart/main/live-telecom.m3u` |
| **`live-unicom.m3u`** | **纯联通宽带**（8 省联通同网 + 咪咕） | `https://edgeone.gh-proxy.org/https://raw.githubusercontent.com/zhanlala/china-iptv-smart/main/live-unicom.m3u` | `https://gh-proxy.org/https://raw.githubusercontent.com/zhanlala/china-iptv-smart/main/live-unicom.m3u` |
| **`live-mobile.m3u`** | **移动宽带**（咪咕免改 hosts + 移动组播 + 缺台兜底） | `https://edgeone.gh-proxy.org/https://raw.githubusercontent.com/zhanlala/china-iptv-smart/main/live-mobile.m3u` | `https://gh-proxy.org/https://raw.githubusercontent.com/zhanlala/china-iptv-smart/main/live-mobile.m3u` |

> TXT 格式（DIYP / 影视仓）只需把地址末尾 `.m3u` 改为 `.txt`。机器可读预筛池：[`pool.json`](pool.json)，每轮质检与拦截明细：[**STATUS.md**](STATUS.md)。

---

## 二、本地轻量极速定制（10~25 秒生成你家网络专属列表）

只需 **Python 3**（无需 `pip install` 第三方包、无需 `ffprobe`、无需代理、无需登录 GitHub）：

```bash
# 自动识别本地省+运营商，秒拉云端 pool.json 并仅测活节点，生成 output/my-live.m3u/.txt
python local_tune.py

# 手动指定归属地（如北京联通）且仅保留同网线路
python local_tune.py --province 北京 --isp 联通 --same-isp-only

# 生成后直接开启极简局域网 HTTP 订阅服务（电视直连 http://你的电脑IP:8090/live.m3u）
python local_tune.py --serve 8090

# 导出脱敏地区权重档案（严格不含个人 IP/路径）并查看共享提交提示
python local_tune.py --export-profile --submit-profile
```

Windows PowerShell 一键脚本：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/run_local_tune.ps1
powershell -ExecutionPolicy Bypass -File scripts/run_local_tune.ps1 -Province 北京 -Isp 联通 -Serve 8090
```

Linux / macOS 一键脚本：

```bash
bash scripts/run_local_tune.sh --serve 8090
```

---

## 三、综合排序权重与三级兜底机制

```text
总分 = 归属地亲和分 (0~45)
     + 客观画质分   (0~30)
     + 本地/历史速度分 (-25~+20)
     + 云端与本地稳定率分 (-10~+10)
```

- **归属地亲和分**：本省同网 `45` > 邻省同网 `34` > 远省同网 `26` > 本省异网 `18`（本省地方台额外提权至 `30`）> 邻省异网 `10` > 远省异网 `4`。
- **客观画质分**：真 4K 50P > 真 4K 25P > 1080p 50P > 1080p 25P + 原盘码率加分（4K 强制 `ffprobe height>=2000`）。
- **速度与实时比分**：优先级为 `本轮本地实测` > `本地 EMA 历史均值` > `同省同网共享 profile` > `云端实测冷启动`。
- **三级兜底**：
  1. 本省节点晚高峰 `503` 满载 → 自动无缝切至邻省/全国同网高分节点；
  2. 本地单次超时 → 按历史成功率温和衰减（避免网络偶发抖动误杀长期好源）；
  3. 零本地脚本 → 直接订阅云端自动更新的 `live-telecom.m3u` / `live-unicom.m3u` / `live-mobile.m3u` / `live.m3u`。

---

## 四、覆盖区域池与上游致谢

- **电信 8 省**：北京电信、河北电信、上海电信、江苏电信、浙江电信、广东电信、四川电信、安徽电信
- **联通 8 省**：北京联通、天津联通、河北联通、山东联通、河南联通、山西联通、辽宁联通、重庆联通
- **移动 2 省**：广东移动、四川移动（外加 45 台咪咕直连 HLS）
- **上游节点与模板致谢**：[Wind5170/IPTV](https://github.com/Wind5170/IPTV)、[q1017673817/iptvz](https://github.com/q1017673817/iptvz)、[xcpab/iptvzu](https://github.com/xcpab/iptvzu)、[adminouyang/231006](https://github.com/adminouyang/231006)、[zhanlala/migu-iptv](https://github.com/zhanlala/migu-iptv)、[zhanlala/bj-telecom-iptv](https://github.com/zhanlala/bj-telecom-iptv)

> 声明：本项目不执行任何全网 IP/端口扫描，仅对公开仓库已发布的节点进行连通性与画质核验，且不存储或转发任何音视频流。
