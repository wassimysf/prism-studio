# Security

## Reporting a problem

Please do not open a public issue. Use **Report a vulnerability** on this repository's Security tab.
(Maintainers: turn it on under Settings > Advanced Security > Private vulnerability reporting.)

## What protects an installation

| Risk | Protection |
|---|---|
| Open server by mistake | Without sign-in, the server refuses to listen on anything but your own computer |
| Stolen database | Passwords are hashed with scrypt; sessions and tokens are stored as hashes; API keys are encrypted with `PRISM_SECRET_KEY` |
| Password guessing | Failed sign-ins are limited per account and address, and answers do not reveal which accounts exist |
| Other websites using your session | Strict same-site cookies, origin checks on every write, and a host name check against DNS rebinding |
| Script injection from imported files | The interface inserts text only as text, and the content security policy allows no inline code |
| Imported code | Read as text. Never imported or executed |
| Requests to internal systems | Every address is checked after DNS lookup and then used as is. Cloud metadata is always blocked, private networks by default in production. Redirects are not followed |
| Leaked API keys | Never returned by the API, never logged, never sent to a different server than the one they were saved for, never sent over plain HTTP to the internet |
| Prompt injection in documents | A model cannot call anything or change a result, and what it writes is filtered against the evidence |
| Unnoticed changes | The activity log records who changed what |

## Known limits

- One installation is one team. There are no per-project permissions.
- Very large or hostile PDFs are limited by size and page count, not by a sandbox. Give sign-in only to people you trust.
- Sign-in limits are counted per replica.
- There is no built-in two-factor sign-in. Use `PRISM_AUTH_MODE=proxy` with your identity provider for that.
- PRISM checks records as they are. It cannot detect records that were invented consistently.
