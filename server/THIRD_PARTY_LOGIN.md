# 第三方登录接入

<p><b>语言 / Languages:</b> <a href="THIRD_PARTY_LOGIN.md">中文</a> · <a href="THIRD_PARTY_LOGIN.en.md">English</a> · <a href="THIRD_PARTY_LOGIN.ja.md">日本語</a> · <a href="THIRD_PARTY_LOGIN.ko.md">한국어</a></p>

管理台 `/admin` 新增「第三方登录」页面；总开关和身份源配置保存到数据库，重启后仍生效；默认关闭

## 配置步骤

1. 在提供方创建 OAuth2 / OIDC 应用，启用 **Authorization Code** 流程
2. 登记服务端回调地址，例如 `https://link.example.com/api/v1/auth/external/callback`；此地址必须与管理台配置完全一致；自定义 API 前缀时相应调整
3. 在管理台添加身份源，填写名称、图标 URL、Client ID、Secret、回调地址；图标建议使用 PNG / JPEG / WebP；客户端加载失败时使用通用账号图标
4. OIDC 填写精确的 Issuer，默认读取其 `/.well-known/openid-configuration`；也可以覆盖发现文档地址和授权、令牌、UserInfo、JWKS 端点；四个端点全部填写且发现文档地址留空时跳过发现；仅 UserInfo 留空时仍尝试发现，没有可用文档则使用 ID Token 中的用户信息；显式指定的发现文档不可用或 Issuer 不匹配时拒绝登录
5. OAuth2 必须填写授权、令牌和用户信息端点，并将稳定用户标识字段改为提供方返回的字段（例如 `id` 或 `data.id`）；昵称字段也支持点号路径；不要使用会改变的昵称或邮箱作为身份标识
6. 打开总开关，启用需要展示的身份源；客户端连接 / 重新连接服务器后会在登录页显示相应图标，悬停显示名称

浏览器启动页、回调页必须通过上述公开域名访问同一个服务端，且浏览器允许该站点 Cookie；客户端本身可以使用同一服务端的内网地址；反向代理需转发整个 API 前缀，包含 `/auth/external/browser/*` 和 `/auth/external/callback`，保留查询参数、Cookie 与 POST 请求体；若部署在路径前缀后，也应在回调配置中包含该前缀

## 表单与兼容配置

基础信息、授权连接、端点配置、用户信息、安全与兼容默认展开；仅附加参数与请求头折叠在高级配置中；OIDC 端点留空时使用发现文档中的值，OAuth2 端点必须手动填写；占位提示随协议和 Issuer 更新；短字段、凭据和 URL 使用不同宽度，窄窗口自动切换单列

| 配置 | 用途 |
| --- | --- |
| 客户端认证方式 | `client_secret_basic`、`client_secret_post`、`none`（公开客户端） |
| PKCE | 默认 S256；仅不支持 PKCE 的旧提供方需要关闭 |
| Scopes | 空格分隔；OIDC 必须包含 `openid` |
| ID Token 签名算法 | RS256/384/512、ES256/384/512、EdDSA；默认只允许 RS256 |
| UserInfo 请求 | GET / POST；Token 默认通过 Bearer 请求头，也可放入 `access_token` 参数 |
| 附加参数和请求头 | JSON 对象，分别应用到授权、令牌、UserInfo 请求；不能覆盖协议安全参数和认证请求头 |
| `response_mode` | 可在附加授权参数中填写 `form_post`；跨站 POST 回调需要 HTTPS Cookie |
| HTTP | 默认拒绝；只有受信任的开发 / 内网提供方才应显式开启 |

OAuth2 没有统一的身份声明规范，必须配置返回稳定用户标识的可信 UserInfo API；本实现面向授权码流程，不支持 implicit、密码授权、SAML、非 JSON Token / UserInfo 响应及提供方私有的签名协议；OIDC 会校验签名、Issuer、Audience、有效期、Nonce、必要的 `azp` / `at_hash`，并核对 UserInfo 的 `sub`

## 账号与登录行为

- 内置注册开关只限制内置用户；第三方首次登录自动创建独立账号
- 身份由「身份源 ID + 稳定用户标识」决定；不同身份源和内置账号互不自动合并，同名、同邮箱也不会串号
- 用户管理搜索框上方始终保留「内置用户」，总开关开启时为每个已启用身份源显示名称标签；禁用 / 删除用户的既有能力同样适用
- 暂停身份源会隐藏入口与标签；重新启用可继续管理其用户；已有用户的身份源不允许删除或改变身份命名空间，应新建身份源或先清理所属用户
- 第三方用户没有本地密码；客户端不显示修改本地密码入口，不保存提供方密码
- 配置变更、关闭总开关会使未完成的登录会话失效；关闭身份源只阻止新登录；需要使已登录用户立即下线时，在用户管理中禁用该用户

登录会话五分钟过期；Windows 等桌面平台通过临时本机回环端口接收返回通知并恢复窗口；Android 使用 `omioclink://oauth/complete` 唤回；浏览器只返回一次性完成凭证，客户端必须同时持有独立会话 Secret 才能领取应用令牌；浏览器 URL 中不传递应用 JWT；取消、超时和领取后的会话均无法再次登录

Client Secret 在数据库中加密保存，管理台读接口只返回是否已设置；编辑时留空保留原值，显式勾选清除才会删除；加密密钥从服务端 JWT 密钥派生；备份时需要同时保留数据目录中的持久化密钥（或环境变量配置的 JWT 密钥）；更换 JWT 密钥后需重新填写各身份源 Secret

Android 在应用私有目录暂存五分钟内有效的授权会话，支持浏览器返回时复用原任务或恢复被回收的进程；恢复前校验原服务器与有效期，只处理匹配会话的回调；完成、取消或过期后清理暂存凭证

EdDSA 的 `at_hash` 按实际签名密钥选择摘要；Ed25519 使用 SHA-512，Ed448 使用 SHAKE256 的 114 字节输出再取左半段；无效摘要或签名仍拒绝登录

表单说明集中在标签后的 i 图标中；鼠标悬停、键盘聚焦或点击图标可查看四语 tooltip，按 Esc 可关闭

客户端授权时在所选身份源按钮内显示进度，同一区域提供等待提示与取消入口；恢复会话时保留对应身份源，旧会话无法识别身份源时显示独立进度；仅浏览器启动失败提示无法打开浏览器，其余未分类异常显示第三方登录失败并记录原因；管理台账号来源标签使用底色突出当前选中项

## 语言与验收

管理台、客户端登录提示、服务端错误和浏览器回调页支持中英日韩四种语言；管理台跟随语言菜单，API 按 `Accept-Language` 协商，浏览器回调按浏览器语言偏好显示；管理台切换语言时保留已填写的表单内容

仓库测试使用模拟提供方响应和真实 RSA / EdDSA 签名覆盖正常流程及安全失败路径，并验证授权会话恢复、取消清理与回调匹配；部署后仍需使用实际提供方在 Windows / Android 上确认公开域名、Cookie、浏览器跳转、回调和应用唤回，并确认管理台和客户端图标 / 标签的视觉效果

协议参考：[OpenID Connect Core](https://openid.net/specs/openid-connect-core-1_0.html)、[Token Hash 实现指南](https://openid.net/specs/openid-connect-token-hash-algorithms-1_0.html)、[原生应用 OAuth2](https://www.rfc-editor.org/rfc/rfc8252)
