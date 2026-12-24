# hubspot-serverless-migrate

On February 1, 2027 HubSpot design manager serverless functions stop running, and every request to `/_hcms/api/` fails. HubSpot says it can't migrate them automatically. The replacement is a developer project, served from `/hs/serverless/`.

This script does the mechanical part of the move:

- one `*-hsmeta.json` per endpoint, with the same path, methods and secrets;
- a small async wrapper per endpoint, so your old `exports.main = (context, sendResponse)` code keeps its callback form and doesn't need a rewrite; MIGRATION.md lists the lines that still need a change;
- `package.json` with the packages the design manager used to preload (projects preload nothing);
- `hs secret add` commands for old `environment` values, which projects don't have;
- a list of the code that needs a hand check, and every page and script that calls `/_hcms/api/`.

One Python file, no dependencies, Python 3.8 or newer. The functions run on HubSpot's servers, not your machine; platform 2026.03 and later runs them on Node.js 24.

## Steps

```
# 1. Back up the design manager
hs cms fetch / dm-backup

# 2. Create a project on the current platform version (command from HubSpot's guide)
hs project create --name my-functions --dest my-functions --project-base app \
  --distribution private --auth static --platform-version 2026.09 \
  --features app-function-endpoint

# 3. Move the functions in
python hs_migrate.py dm-backup --into my-functions

# 4. Read my-functions/MIGRATION.md, then
cd my-functions && hs project validate && hs project upload
```

`hs project upload` deploys right away, so the new URLs answer as soon as it finishes. The old ones keep working until February 1, which gives you time to compare the two before switching pages over.

If your pages and scripts live outside the backup folder, point the caller scan at them with `--theme path/to/theme`.

## What you get

For the `example/dm-backup` folder in this repo, the script writes `example/my-functions`:

```
src/app/functions/
  events-update-hsmeta.json      path events/update, methods [POST], secretKeys [API_BASE, EXAMPLE_API_KEY]
  events-update.js               wrapper
  quote-hsmeta.json              path quote, methods [GET, POST], secretKeys [API_BASE, EXAMPLE_API_KEY]
  quote.js                       wrapper
  legacy/my-theme-api-functions/ your .functions folder, copied as is (helpers included)
  package.json                   axios ^0.19.2
MIGRATION.md
```

The wrapper is the whole trick. Design manager functions answer by calling `sendResponse()`; project functions return the response. The wrapper hands your old function a `sendResponse` that resolves the returned promise:

```js
const legacy = require("./legacy/my-theme-api-functions/quote");

exports.main = async (context) =>
  new Promise((resolve, reject) => {
    try {
      const result = legacy.main(context, resolve);
      if (result && typeof result.then === "function") result.catch(reject);
    } catch (err) {
      reject(err);
    }
  });
```

Part of `MIGRATION.md` for the example:

```
## Check by hand

- api.functions/quote.js:3: context.limits no longer exists; handle HTTP 429 instead
- Form posts with application/x-www-form-urlencoded get HTTP 415 on the new platform; send JSON.
- Requests now time out after 15 seconds instead of 10.

## Pages and scripts that call /_hcms/api/

Switch these to /hs/serverless/ after the new endpoint answers the same as the old one:
- my-theme/templates/home.html:2  /_hcms/api/quote
```

## What it checks in your code

These come from [HubSpot's migration guide](https://developers.hubspot.com/docs/cms/reference/serverless-functions/migrate-design-manager-serverless-to-projects): the key differences table and its note on cookies.

| In old code | On the new platform |
|---|---|
| `context.limits` | gone; a function over the limits gets HTTP 429 |
| `context.secrets`, `context.endpoint` | gone; read secrets with `process.env.NAME` |
| `context.query` | undefined; use `context.params` |
| `if (context.body)` | `context.body` is `{}` when the request has no body |
| `x-client-ip` header | not passed; use `true-client-ip` |
| `require("axios")` and other preloaded packages | must be listed in `package.json` |
| `'Set-Cookie'` in the response | test it on a live page, not only with direct requests |

The script doesn't rewrite your pages. It lists every `/_hcms/api/` call so you can switch them one function at a time, as HubSpot's guide recommends, and roll back by restoring the old URL.

## Before you start

- HubSpot's guide says serverless functions require Content Hub Enterprise. If your account doesn't have it, you have no active design manager functions to move.
- Project functions belong to a private app with static auth.
- Endpoint paths are global across the account. The script stops on two `.functions` folders that define the same path.
- The packages it adds keep the versions the design manager preloaded (axios 0.19.2), so the first comparison tests the move and not an axios upgrade. HubSpot's guide suggests current versions; update them as its follow-up step says, once every endpoint matches. If your code uses `request`, replace it: HubSpot marks it deprecated.

## Tests

```
python -m unittest -v test_hs_migrate
```

Two tests run the generated wrapper in Node and are skipped when Node isn't installed. The tests check the generated files and wrappers locally; they don't upload anything to HubSpot.

## Need it done before February 1?

I can move your functions for a fixed price: the project built and uploaded, each new endpoint compared with the old one, your pages switched over and checked on the live site, before the shutdown date. Open an issue titled "Migration help" with the endpoint table from your MIGRATION.md, and I'll reply with a price and a date.

## License

MIT
