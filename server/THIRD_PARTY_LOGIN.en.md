# Third-party sign-in

<p><b>语言 / Languages:</b> <a href="THIRD_PARTY_LOGIN.md">中文</a> · <a href="THIRD_PARTY_LOGIN.en.md">English</a> · <a href="THIRD_PARTY_LOGIN.ja.md">日本語</a> · <a href="THIRD_PARTY_LOGIN.ko.md">한국어</a></p>

The **Third-party sign-in** page in `/admin` manages a global switch and multiple identity providers; settings persist in the database across restarts and are disabled by default

## Setup

1. Create an OAuth2 / OIDC application at the provider and enable **Authorization Code** flow
2. Register the server callback URL, for example `https://link.example.com/api/v1/auth/external/callback`; it must match the admin settings exactly; adjust it if you use a custom API prefix
3. Add a provider with its name, icon URL, Client ID, Secret and callback URL; use PNG / JPEG / WebP icons; the client shows a generic account icon if loading fails
4. For OIDC, enter the exact Issuer; the default discovery document is `/.well-known/openid-configuration` under that Issuer; you can override the discovery URL and authorization, token, UserInfo and JWKS endpoints; discovery is skipped when all four endpoints are supplied and the discovery URL is blank; if only UserInfo is blank, discovery is still attempted, falling back to ID Token claims when no document is available; an unavailable explicit discovery URL or a mismatched Issuer rejects sign-in
5. For OAuth2, authorization, token and UserInfo endpoints are required; set the stable user ID claim to the provider's field, such as `id` or `data.id`; display name claims also support dotted paths; avoid mutable names or email addresses as identifiers
6. Enable the global switch and each provider you want to offer; after connecting or reconnecting, clients show provider icons on the sign-in screen with names on hover

The browser start and callback pages must reach the same server through the configured public domain, with cookies allowed for that site; the client can connect through a private address for that same server; a reverse proxy must forward the entire API prefix, including `/auth/external/browser/*` and `/auth/external/callback`, preserving query parameters, cookies and POST bodies; include any deployment path prefix in the configured callback URL

## Form and compatibility

The form keeps basic information, authorization connection, endpoints, user information, and security settings expanded; only additional parameters and headers are folded under Advanced settings; blank OIDC endpoints use discovery values, while OAuth2 endpoints must be supplied manually; placeholders update with the protocol and Issuer; short claims, credentials and long URLs use different widths, falling back to one column on narrow screens

| Setting | Behavior |
| --- | --- |
| Client authentication | `client_secret_basic`, `client_secret_post`, or `none` for public clients |
| PKCE | S256 by default; disable only for legacy providers that do not support it |
| Scopes | Space-separated; OIDC requires `openid` |
| ID Token algorithms | RS256/384/512, ES256/384/512, EdDSA; only RS256 is allowed by default |
| UserInfo | GET / POST; tokens normally use the Bearer header, with `access_token` parameters available for compatibility |
| Additional parameters and headers | JSON objects for authorization, token and UserInfo requests; protocol security fields and authentication headers cannot be overridden |
| `response_mode` | Set `form_post` in additional authorization parameters if needed; cross-site POST callbacks require HTTPS cookies |
| HTTP | Rejected by default; enable only for trusted development or private network providers |

OAuth2 does not standardize identity claims; configure a trusted UserInfo API returning a stable user identifier; this implementation supports authorization code flow and does not support implicit flow, password grants, SAML, non-JSON token / UserInfo responses or proprietary signing protocols; OIDC validates signatures, Issuer, Audience, expiry, Nonce, and applicable `azp` / `at_hash` values, and checks that UserInfo `sub` matches the ID Token

## Accounts and sessions

### Subaccount management

Enable Authorize subaccounts in the provider's shield permissions dialog and set the limit per main account; access is off by default and the initial limit is 1; 0 prevents new accounts, disabled accounts still count, and lowering the limit keeps existing accounts

Visit `/accounts` or select Open subaccount management in the permissions dialog; anonymous visitors see enabled external providers; only external main accounts can authenticate, while local users, subaccounts and client JWTs cannot access the management API; owners can search paginated lists, create accounts, edit display names, reset passwords, enable, disable and delete their own children; usernames are globally unique and immutable; children use normal username/password client sign-in independently of local registration

Administrators can expand a main account under its provider to disable or delete its children; owners cannot re-enable children disabled by an administrator; deleting a main account removes its children and their rooms and relationships; disabling subaccount permission, the provider, external login or the parent blocks child sign-in and disconnects online children; each child independently inherits its provider's room limits

The browser uses a separate eight-hour HttpOnly cookie session and CSRF checks for mutations; callbacks carry neither application JWTs nor client polling secrets in URLs; authorization first opens the management page, then requests opening OmiocLink; on desktop the confirmation opens the loopback address in a new tab that hands the one-time code to the client and closes itself; when popups are blocked the navigation runs in the same tab and the client answers 204, so the browser stays on the management page; Android uses the system app protocol prompt; actual behavior depends on browser permissions

Reverse proxies must forward `/accounts` and `/accounts/*` under the API prefix in addition to authentication routes; the public callback domain and client must reach the same server; restart after deployment to create the new tables and upgrade provider permission fields

- The local registration switch only affects local users; first-time third-party sign-in creates a separate account automatically
- Identity is determined by provider ID and stable user ID; local accounts and different providers are never merged automatically, even with matching names or email addresses
- User management always includes Local users; each enabled provider gets a tab named after it when the global switch is on; existing disable / delete actions work for these users too
- Disabling a provider hides its entry and tab; re-enable it to manage its users again; providers with users cannot be deleted or change their identity namespace; create another provider or delete the associated users first
- Third-party accounts have no local password; the client hides local password changes and does not save provider passwords
- A shield permissions icon appears between Edit and Delete in the provider list; set separate private and public room limits per user of that provider, defaulting to 1 private and 2 public rooms for both new and upgraded providers
- Limits count rooms currently owned by each user, independently of room passwords; 0 blocks new rooms of that type; changes apply immediately to new and existing users and lowering a limit keeps existing rooms; deleting frees a slot and changing visibility must fit the target type's limit; joining another user's rooms consumes no slots and local users retain their existing rules
- Room permissions are saved separately from authentication settings; changing limits preserves the Client Secret and ongoing third-party sign-ins
- Configuration changes or disabling the global switch invalidate unfinished login sessions; disabling a provider blocks new sign-ins; disable a user in user management to invalidate their existing application session immediately

Login sessions expire after five minutes; desktop platforms such as Windows receive the browser return through a temporary loopback port and restore the window; Android returns through `omioclink://oauth/complete`; the browser passes only a one-time completion credential, and the client must also hold its separate session Secret to claim an application token; application JWTs are never included in browser URLs; cancelled, expired or claimed sessions cannot sign in again

Client Secrets are encrypted in the database; admin reads expose only whether a Secret exists; leave the field blank to keep it, or explicitly select Clear saved Client Secret to remove it; the encryption key derives from the server JWT secret, so back up the persistent key in the data directory or the configured JWT environment secret along with the database; after changing that key, re-enter each provider's Secret

Form descriptions appear in tooltips on the i icon after each label; hover, focus or click the icon to read the translated help; press Esc to dismiss

During authorization, the selected provider button shows progress, with a waiting message and cancellation nearby; restored sessions retain their provider, while older sessions without a provider ID show separate progress; only browser launch failures report that the browser could not open, while other unclassified errors show a sign-in failure and record the cause; account source tabs in the admin console use a background to highlight the current selection

Android temporarily saves the authorization session in the application's private directory for its five-minute lifetime, allowing the browser return to reuse the original task or recover after process removal; recovery checks the original server and expiry and accepts only a matching session callback; completion, cancellation or expiry clears the saved credentials

EdDSA `at_hash` validation selects the digest from the actual signing key; Ed25519 uses SHA-512, while Ed448 uses 114 bytes of SHAKE256 output before taking the left half; invalid hashes or signatures still reject sign-in

## Languages and verification

The admin console, client sign-in messages, server errors and browser callback page support Chinese, English, Japanese and Korean; the admin console uses its language selector, API messages use `Accept-Language`, and callback pages follow the browser's language preferences; admin language changes keep edited form values intact

Repository tests use simulated provider responses and real RSA / EdDSA signatures to cover successful and rejected flows, plus session recovery, cancellation cleanup and callback matching; after deployment, verify the real provider's public domain, cookies, browser redirects, callback and application return on Windows / Android, plus the appearance of icons and tabs in both themes

References: [OpenID Connect Core](https://openid.net/specs/openid-connect-core-1_0.html), [Token Hash Implementer's Guide](https://openid.net/specs/openid-connect-token-hash-algorithms-1_0.html), [OAuth2 for Native Apps](https://www.rfc-editor.org/rfc/rfc8252)
