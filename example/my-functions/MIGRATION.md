# Design manager functions moved to this project

| Old URL | New URL | Methods | Function file |
|---|---|---|---|
| /_hcms/api/events/update | /hs/serverless/events/update | POST | src/app/functions/events-update.js (uid events_update) |
| /_hcms/api/quote | /hs/serverless/quote | GET, POST | src/app/functions/quote.js (uid quote) |

## Secrets

Existing account secrets are reused. Each one is listed in secretKeys:
- EXAMPLE_API_KEY

These were `environment` values in serverless.json. Projects have no environment block, so add each one as a secret, then read it with process.env as before:

```
hs secret add API_BASE
```

## Packages

Projects preload nothing. Added to src/app/functions/package.json:
- axios ^0.19.2 (the version the design manager preloaded; update it after the move works)

## Check by hand

- api.functions/quote.js:3: context.limits no longer exists; handle HTTP 429 instead
- Form posts with application/x-www-form-urlencoded get HTTP 415 on the new platform; send JSON.
- Requests now time out after 15 seconds instead of 10.

## Pages and scripts that call /_hcms/api/

Switch these to /hs/serverless/ after the new endpoint answers the same as the old one:
- my-theme/templates/home.html:2  /_hcms/api/quote

## Next

1. `hs project validate`, then `hs project upload`. Upload deploys right away.
2. Call each new URL and compare with the old one.
3. Switch the callers above one function at a time, then publish.
4. Delete the old .functions folders only after the new endpoints work on the live site.
