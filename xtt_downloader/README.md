# X & TikTok 批量下载助手（开发中）

当前进度：**第二阶段（核心功能）**。还没有图形界面（第三阶段）和安装包（第五阶段）。

## 目录结构

```
xtt_downloader/
  xttdl/                核心代码（不含界面）
    linkparse.py        链接识别（含短链接）
    models.py           数据类型和错误原因（中文）
    db.py               SQLite 数据库（任务/作品/媒体/作者/日志）
    adapters/x.py       X 采集模块（gallery-dl）
    adapters/tiktok.py  TikTok 采集模块（yt-dlp + gallery-dl）
    collector.py        采集：分页、暂停/停止/续采、重试退避、增量更新
    downloader.py       下载：断点续传、重试、完整性校验、去重、速度统计
    verify.py           文件完整性校验（ffprobe/ffmpeg 解码、Pillow 解码、SHA-256）
    paths.py            目录和文件命名（平台/作者/视频|图片）
    credentials.py      登录凭证存储（Windows DPAPI 加密）、cookies.txt 导入
    engine.py           对外总入口（每个平台一个独立采集线程）
    cli.py              命令行入口（测试用）
  tests/                离线自动化测试（pytest）
  phase1/               第一阶段可行性验证脚本和结果
  phase2/               第二阶段实网测试脚本和结果
  docs/                 各阶段报告
```

## 开发环境运行（开发者用；最终用户不需要）

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt   # 还需要 ffmpeg
.venv/bin/python -m pytest -q tests                 # 离线测试
.venv/bin/python -m xttdl.cli --root ./下载 grab "https://x.com/SpaceX/status/2053173499984818195"
```
