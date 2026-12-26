# ChineseSub

Kodi 21+ 中文字幕插件，同时搜索 Zimuku、ASSRT 射手网(伪)、SubHD 和 OpenSubtitles.com，把字幕下载、解压并对应到正在播放的那一集。

- 四个字幕源并行搜索，一个源出错不影响其他源；结果按字幕源分组，你可以指定哪个排在最前；组内最匹配的在前。
- 用豆瓣、IMDb、TMDB 的编号核对各网站上的作品；还分不清时才请你选一次，并记住你的选择。
- 整季字幕包按集保存，同一文件夹里的其他集也能用上，不覆盖已有字幕。
- 网站要求人工验证时（SubHD 每次下载都要），可以用手机完成验证和下载，再经局域网把文件传给 Kodi。

Zimuku、SubHD 和 OpenSubtitles.com 不需要账号；ASSRT 需要 Token，没有填写时会被跳过。

## 安装

推荐通过仓库安装以接收更新：

1. Kodi 设置 → File manager → Add source → Add network location：

        Protocol:       Web server directory (HTTPS)
        Server address: qzydustin.github.io
        Remote path:    service.subtitles.chinesesubtitles
        Port:           443

2. Add-ons → `Install from zip file` → 安装 `repository.chinesesubtitles-*.zip`。
3. `Install from repository` → `ChineseSub Repository` → 安装 ChineseSub。

也可以从[下载页面](https://qzydustin.github.io/service.subtitles.chinesesubtitles/)直接下载。

从 1.x 升级时，旧设置会清空一次，请重新检查设置；视频和已保存的字幕不受影响。

## 使用

1. 播放影片，打开字幕下载界面，选择 ChineseSub。
2. 如果出现「请确认影视条目」，选择正确的作品。
3. 选择字幕。字幕由 Kodi 按自己的字幕存储设置保存并加载。
4. 字幕包里有几个版本适合当前视频，或无法确定哪个文件适合时，按提示选择文件。
5. 如果字幕的时间轴和影片长度明显不符，例如字幕在影片中段就结束，插件会在选择列表里注明，只有一个文件时先询问是否仍要使用。

建议先完成刮削，确保片名、年份、季/集信息正确。没有结果时，插件会提示修正片名、类型、年份、季集后重搜；也可以在字幕窗口手动搜索，例如输入 `Breaking Bad S04E13`。在修正窗口里填写的内容会记住，同一季的其他集自动沿用；手动搜索只查这一次，不会记到正在播放的影片上。只输入 `S05E01` 时，搜索正在播放的这部剧。

如果选错了作品，在字幕窗口手动搜索正在播放的片名（不写季，或写同一季），插件会忘掉之前的选择，重新判断，需要时再请你选；每次这样搜索都会重选。加上年份可以直接指定是哪一部。

## 设置

| 分类 | 要点 |
| --- | --- |
| 字幕源 | 启用哪些源、哪个排在最前，以及 ASSRT 和 OpenSubtitles.com 的账号 |
| 筛选 | 语言、「只要双语字幕」和是否显示 AI 翻译、机器翻译（默认不显示）。网站没有标明语言的字幕照常显示；打开「只要双语字幕」后，只显示标为双语的 |
| 其他 | 是否保存字幕包里其他集的字幕、代理、检查字幕源、清除缓存 |

### ASSRT Token

1. 在 [assrt.net](https://assrt.net/) 注册并登录。
2. 在用户面板中查看 32 位 API Token。
3. 填到「字幕源 → ASSRT 账号 → API Token」。

ASSRT 限制每分钟的请求次数，同一 Token 或同一网络的人共用。提示「请求过于频繁」时，等一分钟再试。

### OpenSubtitles.com 账号

不需要申请 API Key，插件自带。不登录时每个 IP 每天可以下载 5 次；在「字幕源 → OpenSubtitles.com 账号」填写用户名和密码后，下载使用你账号的额度。

### 密钥的保存方式

Kodi 把 Token、用户名和密码**不加密**地保存在插件的设置文件里。输入框只是在屏幕上隐藏 Token 和密码，能读取 Kodi 数据目录或其备份的人就能看到它们。请不要使用与其他网站相同的密码，也不要分享这个文件。代理地址里的密码也不加密保存，而且会显示在屏幕上。插件不会把这些内容写进日志，缓存里也没有它们的原文。

## 缓存

插件记住三类数据，「设置 → 其他 → 清除缓存」会全部清空，已保存的字幕不受影响：

- 搜索结果，保留 30 分钟，再次打开字幕窗口时不必重新等待。只记有结果的网站；没有结果或出错的网站每次都重新搜索。
- 正在播放的影片或剧集在各网站上对应哪部作品。你选择的一直保留，自动判断的保留 30 天。
- 你在修正窗口里填写的内容，一直保留。

## 手机辅助下载

自动下载遇到人工验证、限流、认证失败、文件暂不可用、返回内容无法识别或压缩包打不开，并且有官方页面可以打开时，插件会询问是否改用手机：

1. 用手机扫描 Kodi 上的二维码，或在手机浏览器输入显示的地址。
2. 在打开的网页上进入官方页面，自己完成验证并下载。
3. 回到该网页，选择刚下载的字幕或压缩包，确认来源后发送。不需要解压。

限制：

- 手机和 Kodi 必须在同一局域网。访客 Wi-Fi、路由器的客户端隔离、VPN 或 Kodi 设备的防火墙都可能让手机连不上，插件不会修改这些设置。
- 只支持私有 IPv4 地址，临时网页最多开启 10 分钟，单个文件不超过 64 MB。
- 文件直接从手机传到 Kodi，不经过任何云端。局域网内的传输是未加密的 HTTP。
- SubHD 可能要求关注微信公众号来验证，这时手机上需要有微信。
- ASSRT 会打开按字幕名搜索的网页（有时只能打开首页），需要自己在站内找到对应的字幕。

插件不会绕过 Cloudflare Turnstile 或微信验证。唯一自动应答的是 Zimuku 的防火墙：它要求重新载入网页，或识别一张数字图片，都由插件在本机完成。

## 遇到问题

先运行「设置 → 其他 → 检查字幕源」，可以检查一个或全部字幕源，不消耗下载额度。

| 字幕源 | 检查的环节 |
| --- | --- |
| Zimuku | 搜索、详情、下载入口 |
| SubHD | 搜索、详情 |
| ASSRT | Token 是否有效 |
| OpenSubtitles.com | 登录（填写了账号时）、搜索 |

- 「需要人工验证」出现在「搜索」一行时，这个网站暂时搜不了，请稍后再试；出现在其他行时，下载可以借助手机。
- 「请求过于频繁」：请稍后再试。
- 「超时」：网站在 10 秒内没有响应。下次搜索会重新尝试。
- 搜索很慢：等待超过 4 秒时，会弹出提示说明还在等哪个网站。如果总是同一个，可以在「设置 → 字幕源」里关掉它。
- 「返回内容无法识别」：多半是网站改版，请到 [GitHub](https://github.com/qzydustin/service.subtitles.chinesesubtitles/issues) 反馈并附上检查结果。

## 开发

[docs/architecture.md](docs/architecture.md) 说明代码结构和搜索流程，[docs/providers.md](docs/providers.md) 说明各站接口和如何新增字幕源。

    python3 -m pip install pytest requests beautifulsoup4
    python3 -m pytest           # 离线测试
    python3 -m pytest --live    # 另外访问真实网站，请勿频繁运行
    ./package.sh                # 把已提交的 HEAD 打包到 dist/

联网测试从环境变量读取密钥，没有设置时跳过相应测试：`CHINESESUB_ASSRT_TOKEN`、`CHINESESUB_OPENSUBTITLES_API_KEY`（可以用插件自带的 Key）。OpenSubtitles.com 的联网测试每次会用掉一次下载额度。

## 许可

GPL-3.0-only

## 致谢

- 字幕服务由 [assrt.net](https://assrt.net/) 提供。
- [QR Code generator library](https://github.com/nayuki/QR-Code-generator)（Project Nayuki，MIT 许可）— 二维码生成代码的来源。
- [svg-captcha-recognize](https://github.com/haua/svg-captcha-recognize) — SubHD 旧版验证码处理的启发，相关代码已不在插件中。
- [guessit](https://github.com/guessit-io/guessit)、[anitomy](https://github.com/erengy/anitomy)、[Sonarr](https://github.com/Sonarr/Sonarr) — 文件名解析的思路和测试名（只用于测试，见 `tests/corpus/NOTICE.md`）。
- [zimuku_for_kodi](https://github.com/pizzamx/zimuku_for_kodi) — Zimuku 站点流程参考。
- Zimuku、ASSRT、SubHD 和 OpenSubtitles.com 提供的字幕资源，以及字幕作者的无偿奉献。

## 声明

本项目仅用于学习与技术研究，不存储、不分发字幕内容。如涉及侵权，请联系删除。
