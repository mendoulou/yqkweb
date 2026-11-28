# yqk Web（一起看 网页版）

本地网页版：首页浏览、搜索、详情、选源/选集/清晰度，浏览器内直接播放。
后端使用随仓库附带的 `yqk.py`（签名 API 流程），视频 HLS 走本地代理避免
CORS / 证书问题，前端用本地 `hls.min.js`。

## 运行

```bash
git clone https://github.com/mendoulou/yqkweb.git
cd yqkweb
python3 server.py --port 8090
# 浏览器打开 http://127.0.0.1:8090
```

可选：

```bash
python3 server.py --port 8090 --open     # 自动打开浏览器
python3 server.py --host 0.0.0.0 --port 8090   # 局域网可访问（无认证，慎用）
```

依赖：Python 3（仅标准库）、同目录 `yqk.py` 和 `hls.min.js`。
不需要 pip / Android / Waydroid。`hls.min.js` 是 hls.js（MIT）。

## 页面功能

- 分类导航（和 APK 一致）：首页 / 电影 / 电视剧 / 动漫 / 奈飞Netflix / 短剧 /
  综艺 / 高清韩剧 / 体育
- 分类页：子分类筛选（电影 18 个、电视剧 8 个、动漫 5 个…）+ 专题行
  （电影 15、电视剧 7、动漫 5、奈飞 30、短剧 15、综艺 4、韩剧 8）
- 首页：热门 hero、热门推荐、27 个专题（首屏 8 个，可加载更多）
- 搜索：按片名搜索
- 详情：18 个播放源、全部剧集、评分/年份/地区/简介；收藏按钮
- 播放：点剧集即解析 `playUrl`，hls.js 播放；超清/标清切换、上一集/下一集、
  从头播放、复制有时效的直链
- 浮窗：播放器里点「浮窗」，拖动标题栏移动、拖右下角缩放、双击标题栏还原；
  播放时标题栏像播放控制器一样自动隐藏，鼠标移入再出现，暂停时保持显示；
  浮窗时仍可浏览/搜索页面。支持浏览器原生「画中画」（系统级浮动窗口）
- 历史 / 收藏 / 继续观看：浏览器 localStorage 保存；首页出现「继续观看」行，
  播放自动从上次位置续播（播放器里可点「从头播放」）
- 深链：`/?category=2`、`/?vodId=488394&ep=9`、`/?q=走马上任`、
  `/?view=history`、`/?view=favorites`

## 架构

```
server.py
  /api/home      header + firstScreen + body，缓存 120s
  /api/category  childListView + topicListView，缓存 120s
  /api/search    keyword
  /api/detail    vodInfo/index -> playerList / epList
  /api/play      playUrl {vodId, epId, vodPlayerKind, vodResolution}
  /api/proxy     HLS manifest 改写 + 分片/key 代理（同源，无 CORS）
  /api/img       封面图代理；失败域名 10 分钟内直接返回占位图
index.html / app.js / style.css / hls.min.js
```

## 注意

- 流地址带 `sign`/`t` 时效，每次播放/换集/换清晰度都重新解析；不要缓存直链。
- 图片来自多个第三方 CDN，部分在当前网络不可达，会显示占位图，不影响播放。
- 游客接口能看免费内容；需要登录/VIP 的片子可能解析失败。
- 播放地址是第三方源，仅供个人本地使用；不要公开分享/再分发。
- 默认只监听 `127.0.0.1`；改成 `0.0.0.0` 会暴露给局域网，且没有任何登录认证。
- 首页第一次加载需要请求 3 个接口（约几秒），之后缓存 2 分钟。
