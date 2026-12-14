# Offline preview dependencies

These browser builds and license files are copied unmodified from the versioned
npm archives. The application does not fetch JavaScript from a CDN at runtime.

| Package | Source path in npm archive | Archive integrity |
|---|---|---|
| DOMPurify 3.5.0 | `dist/purify.min.js` | `sha512-LYC0ZkE8P1V42JsRYTwMdme/2ET8SpOc5AA2eOFjP/IadvRd2fwiT4TVz5vkfy0XUx12aS2UaRkTnfVPNOv9vw==` |
| Marked 15.0.12 | `lib/marked.umd.js` | `sha512-8dD6FusOQSrpv9Z1rdNMdlSgQOIP880DHqnohobOmYLElGEqAL/JvxvuxZO16r4HtjTlfPRDC1hbvxC9dPN2nA==` |

When upgrading, verify the npm archive integrity, copy the license files, update
the script paths in `templates/index.html`, and rerun the Chromium preview tests.
