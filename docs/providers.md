# 字幕源

每个字幕源是 `resources/lib/core/providers/` 下的一个模块。本文先说明四个现有源的接口、限制和验证情况，再说明如何新增一个。

「已验证」只指对真实网站的检查，日期都是 2026-12-25；只用模拟响应测试过的部分会写明。

## 共同规则

- 已知的失败都抛出 `ProviderError`，状态码见 `models.py`。未预料的异常由 `Service` 记为 `parse_error`，不影响其他源。
- `http.ok` 的默认映射：429 是 `rate_limited`，401 是 `authentication_failed`，其他非 2xx 是 `network_error`。
- `rate_limited` 会让该源进入冷却，时长取 `retry_after`，没有时为 60 秒。搜索和下载分开冷却；下载最多等 15 分钟，因为用户可能中途登录。
- `challenge_required` 必须带上人可以打开的官方页面 `page_url`，供手机辅助下载使用。

| 源 | 搜索方式 | 可用于查找的外部 ID | 凭证 |
| --- | --- | --- | --- |
| Zimuku | 作品 → 字幕表 | 无，但作品页提供豆瓣和 IMDb ID | 无 |
| ASSRT | 字幕文本搜索 | 无 | Token |
| SubHD | 作品 → 字幕表 | 豆瓣（电影或季） | 无 |
| OpenSubtitles | ID，其次文本 | IMDb、TMDB、文件哈希 | 内置 API Key，账号可选 |

## Zimuku

模块 `zimuku.py`，网站 `https://zimuku.org`，请求间隔至少 0.5 秒。

| 步骤 | 页面 | 选择器 |
| --- | --- | --- |
| 搜索作品 | `/search?q=…&chost=zimuku.org`，翻页 `p=2` | `div.item div.title p.tt a[href]`，链接形如 `/subs/{id}.html` |
| 作品页 | `/subs/{id}.html` | 标题 `h1`；别名是以「又名：」开头的 `h4`；外部 ID 取自页面链接 |
| 字幕表 | 同上 | `div.subs.box tbody tr`；语言 `td.lang img`；格式 `span.label-info`；字幕组 `a[href*="/t/"]` 或 `span.label-danger` |
| 详情页 | `/detail/{id}.html` | `li.dlsub a[href*="/dld/"]` |
| 下载线路 | `/dld/…` | `a[rel~="nofollow"][href]`，有含 `/download/` 的地址时只用这些，最多试 6 条 |

- 查询依次为「片名 原名 年份」「片名 原名」和各个片名，最多 4 个查询，每个最多 3 页，列出所需的季就停止。季不写进查询词。
- 语言图标的文字依次取 `data-original-title`、`alt`、`title`，都为空时看图标文件名。
- 网站的防火墙可能返回 5 位数字的图片。`ZimukuSolver` 在本机用模板比对识别并应答，每个页面最多 3 次；读不出或仍被拒绝时是 `challenge_required`。
- 下载线路返回网页、JSON 或空内容时换下一条，全部失败时，有网络错误、限流或超时就报告最后一个，否则是 `download_unavailable`；页面结构无法识别是 `parse_error`。

验证情况：离线测试通过；解析器在 2024-09-26 的[存档作品页](https://web.archive.org/web/20240926114428/https://zimuku.org/subs/23709.html)上读出 19 行字幕和两个外部 ID。对现网的搜索、验证码应答和下载还没有验证记录。

## ASSRT

模块 `assrt.py`，官方 API `https://api.assrt.net/v1`（[文档](https://secure.assrt.net/api/doc)），Token 放在 `Authorization: Bearer` 头中。

| 步骤 | 接口 |
| --- | --- |
| 搜索 | `/sub/search`，参数 `q`、`cnt=15`、`filelist=1` |
| 下载 | `/sub/detail?id=…`，得到有时效的签名地址后立即下载，不保存地址 |
| 健康检查 | `/user/quota` |

- 文档写每分钟 20 次请求，2026-12-25 实测的 Token 是 5 次；由同一 Token 或同一 IP 共享，因此一次搜索最多 2 个查询，第一页满 15 条就不再放宽。
- 查询词去掉标点。剧集先搜 `片名 S04E13` 再搜 `片名 S04`。
- 压缩包内的文件列表决定季、集和是否整季包。条目里只有一个字幕文件时先直接下载该文件（`/onthefly/`），网站拒绝时改下整个压缩包；其他条目下载整个压缩包。2026-12-25 实测 `/onthefly/` 返回 493，压缩包正常。
- `page_url` 是用该字幕名搜索的网页：各字幕网页自己的地址规则没有文档，也未能确认。没有结果或下载地址时退回网站首页。
- 搜索词优先用拉丁字母片名，没有时用中文片名。

| 响应中的 `status` | 状态 |
| --- | --- |
| 1、20001 | `authentication_failed` |
| 101（关键词太短）、20900 | `no_results`；下载时 20900 是 `download_unavailable` |
| 30900 | `rate_limited`，默认等 60 秒 |
| 其他 30000–39999 | `network_error` |
| 其他 | `parse_error` |

验证情况：缺少 Token 时返回 20001、健康检查、搜索和下载（退回整个压缩包）已验证；下载到的 RAR 还没有在真实 Kodi 中解压。

## SubHD

模块 `subhd.py`，网站 `https://subhd.tv`，请求间隔至少 0.5 秒。

| 步骤 | 页面或接口 | 选择器或内容 |
| --- | --- | --- |
| 搜索 | `/search/{关键词}`，最多 2 个片名；剧集的每个片名先带「第N季」再不带；每个查询最多 3 页 | `div.mb-4 a[href^="/d/"] img[alt]`；翻页 `ul.pagination a[href]` |
| 作品页 | `/d/{豆瓣 ID}` | 标题 `h1`；类型 `h1 + div span`；外部 ID `h3 a[href]` |
| 字幕表 | 同上 | 区块 `div.bg-white.shadow-sm.rounded-3.mb-5` 的直接子 `div`；带 `bg-light` 的是集数或「合集」标题；字幕链接 `a.link-dark[href^="/a/"]` |
| 准备下载 | 打开 `/a/{sid}`，再 POST `/api/sub/prepare-download` | 返回一次性的 `/down/…` 页面 |
| 下载 | 打开该页面，再 POST `/api/sub/down` | 返回文件地址 |

- 作品 ID 就是豆瓣 ID，所以其他源找到的豆瓣 ID 可以直接打开作品页；页面不存在（404）时改用片名搜索。
- `/down/…` 页面内的 `wechatConfig` 和 `turnstileConfig` 写明是否需要验证。任一项的 `required` 为真时，在最后的 POST 之前停止并报告 `challenge_required`。
- 按页面脚本，中国时区的浏览器即使 `required` 为假也要微信验证。因此本机时区是 UTC+8 或 UTC+6 时同样报告 `challenge_required`；同时区的其他地区也会受影响。
- 提示中含「频率、频繁、上限、次数」或 `dailyLimitReached` 时是 `rate_limited`，但同时含「验证」而没有 `dailyLimitReached` 时是 `challenge_required`；下载步骤的 403、404 是 `download_unavailable`，不当作验证码。

| 检查 | 结果 |
| --- | --- |
| Interstellar、Breaking Bad 第四季的搜索、作品页、字幕表 | 已验证 |
| 下载 | 被要求微信公众号验证，没有取得文件；最后的 POST 和取文件只用模拟响应测试过 |

## OpenSubtitles

模块 `opensubtitles.py`，官方 REST API `https://api.opensubtitles.com/api/v1`（[文档](https://opensubtitles.stoplight.io/docs/opensubtitles-api/e3750fd63a100-getting-started)）。每次请求带 `Api-Key` 和 `User-Agent: ChineseSub v{版本}`；其中的 `VERSION` 必须与 `addon.xml` 的版本一致，有测试检查。

| 步骤 | 接口 |
| --- | --- |
| 搜索 | GET `/subtitles`，最多 2 页，语言 `zh-cn`、`zh-tw`、`zh-ca`、`ze` |
| 登录（可选） | POST `/login`，只在填写了账号时，用于下载和健康检查 |
| 下载 | POST `/download`，参数 `file_id`，消耗额度；得到临时地址后立即下载，不带凭证 |
| 健康检查 | GET `/features?imdb_id=816692`，有账号时加登录，再搜索一次 |

- 剧集用 `parent_imdb_id` 或 `parent_tmdb_id` 加季、集号，否则用单集自己的 ID；电影用 `imdb_id` 或 `tmdb_id`。都没有时按片名搜索。
- 能取得文件哈希时附上 `moviehash`。哈希只读文件首尾各 64 KiB，网络流不计算。
- `ze` 是中文双语，但不说明是哪两种语言，所以只标双语，不标具体语言。
- API Key 是 ChineseSub 自己的，写在 `API_KEY` 常量里：网站管理员要求每个应用内置自己的 Key，不要让用户自行创建（论坛答复 [2026-09-07](https://forum.opensubtitles.com/t/x/7998)、[2026-10-06](https://forum.opensubtitles.com/t/x/8038)）。Key 代表应用，不是秘密。不登录时每个 IP 每天 5 次下载。
- 按 ID 搜不到时，再按片名搜一次；片名优先用拉丁字母的。
- 登录返回的 `base_url` 只在等于 `vip-api.opensubtitles.com` 时使用。

| 响应 | 状态 |
| --- | --- |
| 401，或 403 且内容含 `cannot consume` | `authentication_failed` |
| 406，带重置时间 | `rate_limited`，等到该时间，最多 15 分钟 |
| 406，不带重置时间；或没有下载地址 | `download_unavailable` |
| 429 | `rate_limited` |

验证情况：用内置 Key 不登录时，搜索（按 ID 和按片名，电影和剧集）、健康检查和下载已验证；缺少 API Key 时 `/subtitles` 返回 403，已验证；文件哈希与官方样例一致，已验证（大文件样例用其首尾数据和公布的大小计算）。登录只用模拟响应测试过。

## 新增一个字幕源

以只支持文本搜索、需要 Token 的虚构网站 `example` 为例。先读 `providers/base.py`，那里是完整契约。

### 1. 编写模块

新建 `resources/lib/core/providers/example.py`：

```python
# -*- coding: utf-8 -*-
"""Example (example.com), a text search over subtitles."""
from ..http import MAX_FILE_BYTES, filename_from_headers, ok
from ..models import NO_RESULTS, DownloadedFile, ProviderError, SubtitleCandidate
from .base import Capabilities, Provider

BASE_URL = "https://api.example.com"


class Example(Provider):
    name = "example"
    label = "Example"
    capabilities = Capabilities(required_settings=("token",))
    http_interval = 0.5

    def _get(self, path, **kwargs):
        auth = {"Authorization": f"Bearer {self.settings['token']}"}
        return ok(self.http.get(BASE_URL + path, auth=auth, **kwargs))

    def search_subtitles(self, media, work, ids):
        reply = self._get("/search", params={"q": media.original_title or media.title}).json()
        return [SubtitleCandidate(
            provider=self.name, provider_subtitle_id=str(row["id"]), title=row["name"],
            download_ref=str(row["id"]), page_url=f"https://example.com/sub/{row['id']}",
            langs=["chs"], formats=["srt"]) for row in reply["items"]]

    def download(self, ref):
        resp = self._get(f"/file/{ref}", max_bytes=MAX_FILE_BYTES)
        name = filename_from_headers(resp.headers.get("Content-Disposition"), url=resp.url,
                                     default="subtitle.bin")
        return DownloadedFile(name, resp.content)

    def health_steps(self):
        return [("search", self._check_search)]

    def _check_search(self):
        if not self._get("/search", params={"q": "Interstellar"}).json()["items"]:
            raise ProviderError(NO_RESULTS)
```

要点：

- `name` 用于设置、缓存和插件地址，发布后不要改。
- 一个实例只服务一次任务，在一个线程上运行。不要访问 Kodi、缓存或其他源，也不要自己选择作品。
- 密钥经 `auth` 参数传递，不要写进网址、日志或 `ProviderError` 的原因。
- `download_ref` 是稳定的 ID 或官方页面，不能是签名地址，因为它会被缓存。
- 只填写网站明确给出的字段。季、集可以从 `title` 解析，由 `matching.py` 负责。
- `langs` 和 `formats` 使用 `models.py` 中的代码，网站徽章文字可用 `languages_in` 转换。
- `health_steps` 的环节名只能是 `search`、`detail`、`auth`、`download`，且不能消耗下载额度。

如果网站按作品组织字幕，设置 `works=True` 并实现 `discover_works`，并尽量实现 `verify_work`：每个将被选定的作品都会调用它来核对年份、类型和 ID，读到的页面应留给 `search_subtitles` 使用；这时 `search_subtitles` 会收到选定的 `work`。如果能用外部 ID 查找，在 `id_namespaces` 中声明 `imdb`、`tmdb` 或 `douban`，`ids` 参数里就是可以放心使用的 ID。作品页上的链接用 `identity.page_ids` 转成带作用域的 ID。

### 2. 注册

在 `providers/registry.py` 中导入，并加入 `PROVIDERS`，位置就是默认顺序：

```python
from .example import Example

PROVIDERS = {cls.name: cls for cls in (Zimuku, Assrt, SubHD, OpenSubtitles, Example)}
```

### 3. 设置

在 `resources/settings.xml` 中：

- 在「启用的字幕源」一组加入开关，ID 必须是 `{name}_enabled`：

```xml
<setting id="example_enabled" type="boolean" label="30015" help="">
  <level>0</level>
  <default>true</default>
  <control type="toggle"/>
</setting>
```

- 给 `provider_order_1` 到 `provider_order_4` 各加一个选项 `<option label="30015">example</option>`，再复制一份作为 `provider_order_5`，标签用 `30025`，默认值为 `example`。
- 需要 Token 时，复制 `assrt_token` 所在的组，把设置 ID 改为 `example_token`，标签和说明用新的编号，例如 `30050`、`30051`、`30052`，组的 `id` 也要唯一，`<heading>` 也要改。

在 `resources/lib/kodi/config.py` 的 `load` 中，把 Token 加入 `secrets` 字典；键名与 `required_settings` 一致：

```python
"example": {"token": text("example_token")},
```

启用开关、顺序和请求时限由 `config.py` 按注册表自动读取，不需要其他改动。

### 4. 文本

上面用到的每个编号都要同时加入 `resources/language/resource.language.zh_CN/strings.po` 和 `resources/language/resource.language.en_GB/strings.po`。中文文件的写法如下，英文文件的 `msgstr` 留空：

```po
msgctxt "#30015"
msgid "Example (needs a token)"
msgstr "Example（需要 Token）"
```

### 5. 测试

- 新建 `tests/test_example.py`，用手工删减的小样例离线测试解析、错误映射和下载；样例较大时放在 `tests/fixtures/example/`。
- 访问真实网站的测试加 `@pytest.mark.live`，只在 `--live` 时运行；密钥从环境变量读取，没有时跳过。
- 更新 `tests/test_kodi_adapter.py` 中 `test_defaults` 和 `test_order_survives_duplicates` 的源列表。
- 运行 `python3 -m pytest`。其中 `test_every_string_exists` 会检查两个语言文件是否缺少文本。
- 在本文件中补上新源的接口、限制和验证情况，并更新 `README.md`。
