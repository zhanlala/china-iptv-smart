# 脱敏地区测速权重档案（`profiles/`）

本目录用于存放各地区用户自愿导出的**脱敏网络测速权重**（文件命名格式：`<省份>-<运营商>.json`，如 `北京-电信.json`、`北京-联通.json`、`上海-联通.json`）。

## 隐私承诺（严禁包含任何个人敏感信息）

所有通过 `python local_tune.py --export-profile` 导出的文件**严格不含**：
- 任何个人公网 IP、内网 IP 或网关地址
- 任何电脑主机名、用户名或本地文件路径
- 任何账号、Token 或 Cookie

仅包含脱敏后的聚合统计指标：
- `province` / `isp`：归属省份与运营商（例如 `北京` / `联通`）
- `region_weights`：各运营商区域节点池在当前地区的 EMA 平均延迟（`ema_ttfb_ms`）、平均吞吐（`ema_speed_mbps`）、平均实时比（`ema_ratio`）与成功率（`ok_rate`）
- `node_weights`：公开 `udpxy` 节点（本来就是 GitHub 公开仓库发布的地址）在当前地区的历史测速权重

## 如何贡献权重帮助同省同网用户？

```bash
# 1. 本地跑完测速并导出脱敏权重 JSON
python local_tune.py --export-profile

# 2. 若本机安装了 gh CLI 且已登录，可尝试一键提交
python local_tune.py --submit-profile
```

未安装 `gh` 也可直接把 `profiles/<省份>-<运营商>.json` 拖拽上传到本仓库 `profiles/` 目录发起 PR。云端 `cloud_probe.py` 与其他同省同网用户的 `local_tune.py` 会自动读取这些档案作为冷启动排序先验权重。
