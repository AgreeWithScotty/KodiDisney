# KodiDisney

Kodi 21 repository for KodiDisney add-ons.

Add `https://agreewithscotty.github.io/KodiDisney/` in Kodi's File manager. Install from zip file and choose `repository.kodidisney-0.1.0.zip`.

The testing feed is `https://agreewithscotty.github.io/KodiDisney/testing/`. Install `repository.kodidisney.testing-0.1.0.zip` from that folder. It reads the testing info, checksum, and datadir.

## Branches

| Branch | Role |
| --- | --- |
| `main` | New builds. GitHub Pages serves this branch's `docs/` folder. |
| `testing` | Same commit as `main` until a build is held for testing. The Update repository workflow publishes add-on folders from `testing` to `docs/testing`. |
| `release` | Public source. It currently has the branch map and the workflows only. The Update repository workflow publishes add-on folders from `release` to the public feed (`docs/` on `main`). |

`plugin.video.kodidisney` 0.1.0 is Smooth Disney+. It is published on the testing feed, not the public feed.

`repository.kodidisney` 0.1.0 reads the public Pages feed:

- info: `https://agreewithscotty.github.io/KodiDisney/addons.xml`
- checksum: `https://agreewithscotty.github.io/KodiDisney/addons.xml.md5`
- datadir: `https://agreewithscotty.github.io/KodiDisney/` (`zip="true"`)

## Update repository

The **Update repository** action is manual. Run it from the Actions tab on `main`. It reads directories that contain `addon.xml` on `testing` and writes `docs/testing`, and reads those directories on `release` and writes the public feed. A branch with no add-on folders does not change that feed, so the public files stay as they are until `release` has add-ons to publish.

Rebuild locally from the branch tips:

```bash
python3 tools/build_repo.py --testing-ref testing --release-ref release
```

Publish the working tree to the testing feed only with `python3 tools/build_repo.py --testing-source .`. That command does not change the public feed.
