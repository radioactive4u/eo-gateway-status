# EO Gateway Status

Independent, read-only status signal for open Earth Observation data gateways and public bathymetry services. It is a community utility for people running automated, cloud-native GIS pipelines. It is not an official status page, and it is not a critique of any provider.

Live site: <https://radioactive4u.github.io/eo-gateway-status/>

GitHub Actions probes every **15 minutes** (`*/15 * * * *`) from `us-github-actions` / `US (GitHub Actions)`, commits the machine-readable feeds, and republishes the Pages site. GitHub may delay a scheduled run when hosted runners are busy.

Official channels are authoritative:

- [NASA Earthdata Status](https://status.earthdata.nasa.gov/)
- [Earthdata Forum](https://forum.earthdata.nasa.gov/)
- [ASF User Support](mailto:uso@asf.alaska.edu)
- [Copernicus Operations Dashboard](https://operations.dashboard.copernicus.eu/index)
- [Microsoft Planetary Computer](https://planetarycomputer.microsoft.com/)

## Status page tabs

The dashboard has two clickable tabs:

| Tab | Hash | What it shows |
| --- | --- | --- |
| **Earth Observation** | default, or `#eo` | The 10 EO gateway probes and the Data Freshness table |
| **Bathymetry** | `#bathymetry` | The 5 public ocean-bathymetry gateway probes |

Each tab carries a status dot and count badge, so a Bathymetry outage is visible from the default Earth Observation tab. `#bathymetry` opens the Bathymetry tab directly.

## Earth Observation gateway probes

These 10 unauthenticated reachability checks appear on the Earth Observation tab.

| Gateway | Probe | Healthy result |
| --- | --- | --- |
| NASA Earthdata Login (EDL) | `https://urs.earthdata.nasa.gov/` | HTTP 200 |
| NASA CMR STAC API | `https://cmr.earthdata.nasa.gov/stac` | HTTP 200 JSON |
| ASF DAAC Search API | `https://api.daac.asf.alaska.edu/health` | HTTP 200 JSON |
| ASF NISAR Earthdata Cloud Gateway | `https://nisar.asf.earthdatacloud.nasa.gov/s3credentials` | HTTP 302 or 307 to `urs.earthdata.nasa.gov`. HTTP 5xx is an outage. |
| NASA OB.DAAC / OceanColor | `https://oceandata.sci.gsfc.nasa.gov/` | HTTP 200 |
| LP DAAC Earthdata Cloud Gateway | `https://data.lpdaac.earthdatacloud.nasa.gov/s3credentials` | HTTP 302 or 307 to `urs.earthdata.nasa.gov` |
| Copernicus Data Space Ecosystem STAC | `https://catalogue.dataspace.copernicus.eu/stac` | HTTP 200 JSON |
| Microsoft Planetary Computer STAC | `https://planetarycomputer.microsoft.com/api/stac/v1` | HTTP 200 JSON |
| Element 84 Earth Search STAC | `https://earth-search.aws.element84.com/v1` | HTTP 200 JSON |
| NOAA CoastWatch ERDDAP | `https://coastwatch.noaa.gov/erddap/version` | HTTP 200 |

Two URLs differ from the obvious first guess, on purpose:

- The ASF search URL with only `output=count&maxResults=1` returns HTTP 400 until a real search field is set, and a collection-wide count is more work than a status probe should cause. The probe uses the Search API health document on the same host.
- CoastWatch `/erddap/info/index.json` redirects to a large dataset index. The probe uses the small `/erddap/version` string.
- LP DAAC is checked at the Cumulus protected-gateway credential URL. A login redirect is healthy. The AppEEARS product list is much larger, so it is not polled.

## Bathymetry gateway probes

These 5 unauthenticated metadata checks appear on the Bathymetry tab. Each probe is one read-only GET of a public WMS or ArcGIS REST metadata document. Tiles and full grids are not downloaded.

| Gateway | Probe | Healthy result |
| --- | --- | --- |
| GEBCO / Seabed 2030 WMS | `https://wms.gebco.net/mapserv?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0` | HTTP 200 |
| NOAA NCEI Multibeam Bathymetry | `https://gis.ngdc.noaa.gov/arcgis/rest/services/web_mercator/multibeam_dynamic/MapServer?f=json` | HTTP 200 JSON |
| CHS NONNA Bathymetry | `https://nonna-geoserver.data.chs-shc.ca/geoserver/wms?service=WMS&request=GetCapabilities` | HTTP 200 |
| EMODnet Bathymetry WMS | `https://ows.emodnet-bathymetry.eu/wms?service=WMS&request=GetCapabilities` | HTTP 200 |
| AusSeabed / GA Bathymetry | `https://services.ga.gov.au/gis/rest/services/Bathymetry_Topography/MapServer?f=json` | HTTP 200 JSON |

WMS GetCapabilities documents are larger than the 8 KB gateway body cap. Those probes still record HTTP status and a capped prefix. The EMODnet WMTS capabilities URL returned HTTP 403 in live checks, so the probe uses the WMS metadata endpoint. The AusSeabed GeoServer GetCapabilities document was slower and larger than the Geoscience Australia Bathymetry MapServer JSON, so the probe uses that REST metadata URL. NOAA NCEI also publishes NOS BAG bathymetry on the same ArcGIS host; the multibeam MapServer JSON is the smaller check.

Endpoints live in [`config/gateways.json`](config/gateways.json).

## Data freshness

HTTP 200 is not the same as a current archive. A publishing backlog can leave a catalog reachable while the newest granule is days old. Alongside the gateway probes, the monitor runs one unauthenticated catalog search per stream and records the newest valid granule. These 6 "reachable but stale" streams appear on the Earth Observation tab.

| Stream | Catalog | Fresh | Delayed | Stale |
| --- | --- | --- | --- | --- |
| Sentinel-2 L2A | Copernicus CDSE STAC `sentinel-2-l2a` | ≤ 36h | ≤ 72h | > 72h |
| Sentinel-1 GRD | Copernicus CDSE STAC `sentinel-1-grd` | ≤ 36h | ≤ 72h | > 72h |
| VIIRS NOAA-20 surface reflectance | NASA CMR `VJ109GA.002` | ≤ 72h | ≤ 120h | > 120h |
| HLS Sentinel-2 | NASA CMR `HLSS30` v2.0 | ≤ 72h | ≤ 144h | > 144h |
| Sentinel-2 L2A | Element 84 Earth Search | ≤ 36h | ≤ 72h | > 72h |
| Sentinel-2 L2A | Microsoft Planetary Computer | ≤ 36h | ≤ 72h | > 72h |

Age uses the acquisition timestamp (`datetime` or CMR `time_start`). `published` and `updated` are stored when the catalog returns them. Timestamps in the future are ignored, and the search asks for several newest records so one bad timestamp cannot hide the real latest granule.

VIIRS daily granules use midnight UTC as `time_start`, so a healthy "yesterday" granule can already be almost 48 hours old. That is why the VIIRS window is wider than Sentinel-2. SNPP `VNP09GA` currently stops at 2026-11-02 in CMR, so the VIIRS stream uses the NOAA-20 collection that is still publishing.

## Machine-readable feeds

The same files the page reads are published with the site:

| Feed | Live URL | Contents |
| --- | --- | --- |
| Current snapshot | <https://radioactive4u.github.io/eo-gateway-status/data/status.json> | Latest gateway and freshness state, vantages, sparklines, and uptime |
| Retained checks | <https://radioactive4u.github.io/eo-gateway-status/data/history.json> | Up to 672 checks per gateway, per vantage, plus a freshness window per stream |
| Incident feed | <https://radioactive4u.github.io/eo-gateway-status/rss.xml> | Quiet RSS of confirmed outages, recoveries, and stale-data events |

Each gateway in `data/status.json` carries a `domain` field, `"eo"` or `"bathymetry"`. Existing gateway fields stay in place. `overall` still summarizes every gateway. `overall_by_domain` is the same rollup split by tab. A missing `domain` is treated as Earth Observation.

`data/status.json` includes a 48-check sparkline and a 7-day-style uptime figure per vantage. Uptime uses the retained window, up to 672 checks (about seven days at a 15-minute cadence). Fewer checks are labeled as a sample count rather than as seven days.

`rss.xml` publishes an entry when a gateway becomes **down**, when a confirmed outage returns to **operational**, when a data stream becomes **stale**, and when a stale stream recovers. A single blip and a regional split do not enter the feed.

## How a status is decided

Each check is one of:

| Class | Meaning | Healthy? |
| --- | --- | --- |
| `ok` | Expected 2xx, and JSON where the endpoint is a JSON API | yes |
| `auth_redirect` | Expected redirect to the configured login host | yes |
| `rate_limited` | HTTP 429 | no |
| `gateway_error` | HTTP 5xx, including 502, 503, and 504 | no |
| `timeout` | No response within 15 seconds | no |
| `tls_error` | TLS handshake or certificate failure | no |
| `connection_error` | DNS, connection, or other transport failure | no |
| `unexpected_status` | Any other HTTP result | no |

Consecutive failures are counted per gateway, per vantage:

- `0` failures → **operational**
- `1` failure → **degraded** (a single blip, not an outage)
- `2` or more → **down**

A healthy check resets the streak. The monitor never marks a gateway down from one failed check.

### Vantages

A vantage is a named place the probe runs from, such as `us-github-actions` / `US (GitHub Actions)`. The status file keeps each vantage's latest result:

```json
"vantages": {
  "us-github-actions": {
    "label": "US (GitHub Actions)",
    "region": "us",
    "country": "US",
    "status": "operational",
    "classification": "ok",
    "http_status": 200,
    "latency_ms": 120
  }
}
```

Private IP addresses are not collected or published. Labels have to be place names.

With one vantage, the gateway keeps that vantage's state. With two or more fresh vantages:

- every vantage operational → **operational**
- exactly one vantage failing → **regional** (a CDN, network, or source-IP issue is more likely than a global outage)
- every vantage **down** → **down**
- more than one failing, but not all down → **degraded**

A vantage with no check inside four probe intervals (60 minutes at the default cadence) is stale. Stale vantages are left out of the rollup. The page keeps showing them when they are the only sample, and tucks them into an inactive note once a fresher vantage is reporting.

## For gateway maintainers

Please open an [issue](https://github.com/radioactive4u/eo-gateway-status/issues/new) or a pull request if you operate one of these gateways. A preferred lightweight health endpoint, a slower cadence, or a note about planned maintenance will be treated as the source of truth for that probe.

Probe hygiene:

- Read-only `GET` only. Redirects are not followed, so a login redirect stays a redirect.
- One attempt. No retries and no parallel fan-out.
- 15-second timeout. Gateway responses are capped at 8 KB. Freshness catalog searches allow a larger JSON body, currently 256 KB, because STAC and CMR records include geometry.
- Freshness searches use public STAC or CMR endpoints and do not send credentials.
- User-Agent on every request: `eo-gateway-status/1.0 (+https://github.com/radioactive4u/eo-gateway-status)`
- Default cadence is every 15 minutes, from one GitHub-hosted runner unless another vantage is added.
- Expected Earthdata Login redirects on protected gateways count as healthy.
- Results record the vantage label and region, never a raw probe IP.

## Add another vantage

Run the same probe somewhere else and merge the snapshot. Do not give the extra runner write access to `data/` if a snapshot URL is enough.

```bash
python3 scripts/probe.py \
  --vantage ca-cron \
  --vantage-label "Canada (external cron)" \
  --vantage-region ca \
  --vantage-country CA \
  --snapshot-only \
  --snapshot-out /tmp/ca-snapshot.json
```

Host that JSON at an HTTPS URL, then dispatch the merge workflow. The token needs `repo` scope (or fine-grained contents and actions permission) because `repository_dispatch` is limited to people who can write to the repository:

```bash
curl -X POST \
  -H "Authorization: Bearer $GITHUB_TOKEN" \
  -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/radioactive4u/eo-gateway-status/dispatches \
  -d '{"event_type":"vantage-probe","client_payload":{"snapshot_url":"https://example.com/ca-snapshot.json"}}'
```

The same URL can be passed to **Actions → Probe and deploy → Run workflow** in the `snapshot_url` field. To merge a file locally:

```bash
python3 scripts/merge_vantage.py --snapshot /tmp/ca-snapshot.json
```

The snapshot carries classifications only. Consecutive failures, the regional rollup, history, and RSS are applied here, so a second vantage cannot invent its own definition of "down". Unknown gateway ids are ignored. Re-sending the same `checked_at` does not double-count.

The page reads vantage labels from `status.json`, so a new vantage shows up beside `US (GitHub Actions)` without a frontend change.

## Enable GitHub Pages

The workflow file is `.github/workflows/probe-and-deploy.yml`. It runs on a 15-minute schedule, on every push to `main` (ignoring probe-data commits), and on demand.

After this repository is on `main`:

1. Open **Settings → Pages**.
2. Under **Build and deployment**, set **Source** to **GitHub Actions**.
3. Open **Settings → Actions → General → Workflow permissions** and select **Read and write permissions**. The workflow requests `contents: write` so it can commit `data/status.json`, `data/history.json`, and `rss.xml`, and `pages: write` plus `id-token: write` so it can deploy.
4. Open **Actions → Probe and deploy → Run workflow** once if the first run stopped at the deploy job before Pages was switched to GitHub Actions.
5. The site is then served at <https://radioactive4u.github.io/eo-gateway-status/>.

The probe commits data back to `main` and also uploads the static site as a Pages artifact. Paths in the page are relative (`data/status.json`, `data/history.json`, `rss.xml`), so the project-site subpath works.

There is nothing to install on a server. The Python is the standard library only.

## Develop locally

```bash
python3 -m unittest discover -s tests -v
python3 scripts/probe.py \
  --vantage us-east \
  --vantage-label "US East" \
  --vantage-region us-east \
  --vantage-country US
python3 -m http.server 8765
```

Then open <http://127.0.0.1:8765/>. Use `#bathymetry` to open the Bathymetry tab.

The default `--vantage` is `us-github-actions` with the label `US (GitHub Actions)`, which is what the scheduled workflow passes. Override it when the probe is not running on a GitHub-hosted runner.

## Layout

```
config/gateways.json          Probe targets, domains, freshness streams, and cadence
scripts/probe.py              One vantage, one pass
scripts/merge_vantage.py      Fold an external snapshot into the shared files
scripts/status_logic.py       Failure classes, streaks, rollup, RSS
data/status.json              Current snapshot
data/history.json             Retained checks
rss.xml                       Quiet incident feed
index.html                    Static dashboard
.github/workflows/probe-and-deploy.yml
```

## License

[MIT](LICENSE)
