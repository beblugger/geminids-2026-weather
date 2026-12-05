# 2026 双子座流星雨 · 观测夜多模式云量自动追踪

通过 GitHub Actions 每 3 小时自动抓取 Open-Meteo 的 **8 个确定性模式**（ECMWF IFS / GFS / ICON / UM / ARPEGE / GSM / GRAPES / GEM）与 **4 个集合预报模式**（EC-ENS / GEFS / ICON-EPS / GEM-ENS），自动重绘 5 个候选观测点的逐小时云量热力图与观星适宜度，并发布到 GitHub Pages。

## 实时预览

- **实时网页（推荐手机打开 / 转二维码）**：https://beblugger.github.io/geminids-2026-weather/
- **单地高清卡片直链**：
  - 主选 · 东台黄海森林公园（野鹿荡）：`docs/sites/cloud_yld.png`
  - 备选 01 · 崇明东滩：`docs/sites/cloud_dongtan.png`
  - 备选 02 · 千岛湖：`docs/sites/cloud_qdh.png`
  - 备选 03 · 安徽歙县：`docs/sites/cloud_shexian.png`
  - 校内加场 · 闵行校区（12/14–12/15 极大夜）：`docs/sites/cloud_minhang.png`
- **5 地全景总览**：`docs/cloud_all.png`
- **结构化数据**：`docs/meta.json`

## 手动触发更新

进入本仓库的 **Actions → Update Geminids 2026 Cloud Forecast → Run workflow** 即可立即刷新；2026-12-15 之后定时任务会自动停止。
