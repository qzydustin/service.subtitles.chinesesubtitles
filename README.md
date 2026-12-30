# ChineseSub

ChineseSub 是适用于 Kodi 21 及以上版本的中文字幕插件。播放电影或剧集时，可以直接在 Kodi 中搜索、下载和加载字幕。

- 同时搜索 Zimuku、ASSRT 射手网(伪)、SubHD 和 OpenSubtitles.com，最匹配的字幕排在前面。
- 自动识别正在播放的影片；无法确定时由你选择，并记住结果。
- 下载整季字幕包时，同时保存同一文件夹中其他集的字幕，不覆盖已有字幕。
- SubHD 等网站下载前需要人工验证，可以用手机完成，再把字幕发送到 Kodi。

Zimuku、SubHD 和 OpenSubtitles.com 安装后即可使用。ASSRT 需要填写 Token，否则会自动跳过。

## 安装

推荐用方法一或方法二安装插件库，以后插件会自动更新。

### 方法一：输入网址

1. 打开 Kodi 的「设置 → 文件管理 → 添加源」（File manager → Add source），输入以下网址，起一个名称后保存：

        https://qzydustin.github.io/service.subtitles.chinesesubtitles/

2. 打开「插件 → 从 zip 文件安装」（Install from zip file），进入刚添加的源，安装 `repository.chinesesubtitles-*.zip`。如果 Kodi 提示禁止从未知来源安装，按提示开启后再试。
3. 打开「从库安装」（Install from repository），进入 ChineseSub Repository，安装 ChineseSub。

### 方法二：添加网络位置

第 1 步改为在「添加源」中依次选择「浏览」和「添加网络位置」（Add network location），填写以下内容，其余步骤与方法一相同：

    协议（Protocol）：WEB 服务器目录（HTTPS）
    服务器地址（Server address）：qzydustin.github.io
    远程路径（Remote path）：service.subtitles.chinesesubtitles
    端口（Port）：443

### 方法三：下载安装包

从[下载页面](https://qzydustin.github.io/service.subtitles.chinesesubtitles/)下载 zip 文件，复制到 Kodi 设备上，再用「从 zip 文件安装」选择它。安装 `repository.chinesesubtitles-*.zip` 后仍需完成方法一的第 3 步；安装 `service.subtitles.chinesesubtitles-*.zip` 则直接装好插件，但不会自动更新。

### 从 1.x 升级

升级后，原有设置会被清空，请重新设置。已保存的字幕不受影响。

## 使用

播放视频时打开字幕下载窗口，选择 ChineseSub，再从搜索结果中选择字幕即可。

- **字幕包中有多个文件**：插件会让你选择与当前视频匹配的字幕。
- **字幕可能不匹配**：字幕与视频的时长相差较大时，插件会提醒你。
- **没有找到字幕**：按提示修改片名、年份或季集后重新搜索。插件会记住修改，同一季的其他集同样适用。也可以从手机上传自己的字幕。
- **影片识别错误**：在字幕窗口用「人工搜索字符串」（Manual search string）搜索这部影片的片名，建议加上年份，插件会重新识别。
- **搜索其他影片或某一集**：同样使用「人工搜索字符串」，例如 `Breaking Bad S04E13`。只输入 `S05E01`，则搜索当前剧集的第 5 季第 1 集。

经 Kodi 刮削、片名和季集正确的视频，识别最准确。

## 设置

在插件设置中可以选择启用哪些字幕源、优先显示哪一个，也可以按语言筛选，或只显示双语字幕。AI 翻译和机器翻译的字幕默认不显示。

**ASSRT**：在 [assrt.net](https://assrt.net/) 注册并登录，从用户面板复制 API Token，填入「字幕源 → ASSRT 账号 → API Token」。

**OpenSubtitles.com**：不登录时每天可以下载 5 次。在「字幕源 → OpenSubtitles.com 账号」填写用户名和密码后，下载次数按自己的账号计算。

## 用手机下载

有些网站下载前要求人工验证，在电视上不便操作。这时插件会询问是否改用手机下载：

1. 用手机扫描电视上的二维码。
2. 打开字幕页面，完成验证并下载。
3. 返回扫码打开的网页，选择刚下载的文件，发送到 Kodi。压缩包无需解压。

也可以上传自己的字幕：选择搜索结果最后一行「从手机上传字幕」，扫码后选择字幕文件或压缩包即可。

手机和 Kodi 需在同一局域网内，网页 10 分钟内有效。SubHD 可能要求使用微信验证。

## 常见问题

先运行「设置 → 其他 → 检查字幕源」，确认是哪个字幕源出了问题。

- **搜索很慢**：搜索超过 4 秒时，插件会提示正在等待哪个字幕源。如果总是同一个，可以在设置中将其关闭。
- **请求过于频繁**：请等待一分钟后重试。
- **手机无法打开网页**：检查手机是否连接了访客 Wi-Fi 或 VPN，路由器是否开启了设备隔离。
- **结果有误或没有更新**：搜索结果会保留 30 分钟，可以用「设置 → 其他 → 清除缓存」立即清除。
- **网站返回异常**：通常是网站改版所致，请到 [GitHub](https://github.com/qzydustin/service.subtitles.chinesesubtitles/issues) 反馈，并附上检查结果。

## 开发

[docs/architecture.md](docs/architecture.md) 说明代码结构和搜索流程，[docs/providers.md](docs/providers.md) 说明各字幕源的接口，以及如何新增字幕源。

    python3 -m pip install pytest requests beautifulsoup4 Kodistubs
    python3 -m pytest           # 离线测试
    python3 -m pytest --live    # 另外访问真实网站，请勿频繁运行
    ./package.sh                # 把已提交的 HEAD 打包到 dist/

联网测试从环境变量 `CHINESESUB_ASSRT_TOKEN` 和 `CHINESESUB_OPENSUBTITLES_API_KEY` 读取密钥，未设置时跳过相应测试。OpenSubtitles.com 可以使用插件自带的 Key，每次测试会占用一次下载次数。

## 许可

GPL-3.0-only

## 致谢

- 字幕由 [Zimuku](https://zimuku.org/)、[ASSRT 射手网(伪)](https://assrt.net/)、[SubHD](https://subhd.tv/) 和 [OpenSubtitles.com](https://www.opensubtitles.com/) 提供，感谢这些网站，以及所有无偿制作和分享字幕的作者。
- [QR Code generator library](https://github.com/nayuki/QR-Code-generator)（Project Nayuki，MIT 许可）提供了二维码生成代码。
- [svg-captcha-recognize](https://github.com/haua/svg-captcha-recognize) 为 SubHD 旧版验证码的处理提供了思路，相关代码现已移除。
- [guessit](https://github.com/guessit-io/guessit)、[anitomy](https://github.com/erengy/anitomy) 和 [Sonarr](https://github.com/Sonarr/Sonarr) 为文件名解析提供了思路和测试样例，样例仅用于测试，详见 `tests/corpus/NOTICE.md`。
- [zimuku_for_kodi](https://github.com/pizzamx/zimuku_for_kodi) 为接入 Zimuku 提供了参考。

## 声明

本项目仅用于学习与技术研究，不存储、不分发字幕内容。如涉及侵权，请联系删除。
