const assert = require("node:assert/strict");
const config = require("@nicxe/semantic-release-config")({
  componentDir: "custom_components/smhi_weather_context",
  manifestPath: "custom_components/smhi_weather_context/manifest.json",
  projectName: "SMHI Weather Context",
  repoSlug: "Nicxe/smhi_weather_context",
  notifyIssues: false
});

// Refuse changes to the shared publishing defaults until they have been reviewed.
assert.deepEqual(config.branches, ["main", { name: "beta", prerelease: true }]);
assert.deepEqual(
  config.plugins.map(([name]) => name),
  [
    "@semantic-release/commit-analyzer",
    "@semantic-release/release-notes-generator",
    "@semantic-release/exec",
    "@semantic-release/github"
  ]
);

const plugins = Object.fromEntries(config.plugins);
const github = plugins["@semantic-release/github"];
assert.equal(github.draftRelease, true);
github.successCommentCondition = false;
github.assets = [
  { path: "smhi_weather_context.zip", label: "SMHI Weather Context" },
  { path: "smhi_weather_context.zip.sha256", label: "SHA-256 checksum" },
  { path: "smhi_weather_context.zip.spdx.json", label: "SPDX SBOM" }
];

plugins["@semantic-release/exec"].prepareCmd = [
  "python3 scripts/build_release.py",
  "--component custom_components/smhi_weather_context",
  "--output smhi_weather_context.zip",
  "--version ${nextRelease.version}",
  "&& python3 scripts/verify_release.py --artifact-version ${nextRelease.version}"
].join(" ");

module.exports = config;
