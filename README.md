# KodiDisney

## Branches

| Branch | Role |
| --- | --- |
| `main` | New builds. GitHub Pages serves `docs/` from this branch. |
| `testing` | Same commit as `main` for now. The Update repository workflow publishes add-on folders from `testing` to `docs/testing` on `main`. |
| `release` | Public source. This branch has the branch map and the workflows only. The Update repository workflow publishes add-on folders from `release` to the public feed (`docs/` on `main`). |

## Feeds

- Public info: https://agreewithscotty.github.io/KodiDisney/addons.xml
- Public checksum: https://agreewithscotty.github.io/KodiDisney/addons.xml.md5
- Public datadir: https://agreewithscotty.github.io/KodiDisney/
- Testing: https://agreewithscotty.github.io/KodiDisney/testing/

File manager source: https://agreewithscotty.github.io/KodiDisney/
Install zip: `repository.kodidisney-0.1.0.zip`
