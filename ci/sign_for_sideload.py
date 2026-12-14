"""Create the upstream Release entitlements before ad-hoc packaging.

The upstream source uses Xcode build-setting macros. Because our CI archives
without a developer certificate, Xcode does not produce expanded entitlements.
Expand the original Release values; SideStore must still re-sign with the
user's real development certificate before installation.
"""
import argparse
import pathlib
import plistlib
import re
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
RELEASE_TEAM = "AAAAA11111"  # Upstream xcconfigs/Global.xcconfig, not a real key.
SOURCES = {
    "LiveContainer.app": ROOT / "entitlements.xml",
    "LaunchAppExtension.appex": ROOT / "LaunchAppExtension/LaunchAppExtension.entitlements",
    "ShareExtension.appex": ROOT / "ShareExtension/ShareExtension.entitlements",
    "LiveProcess.appex": ROOT / "LiveProcess/LiveProcess.entitlements",
}

def expand(source, bundle_id):
    replacements = {
        "DEVELOPMENT_TEAM": RELEASE_TEAM,
        "PRODUCT_BUNDLE_IDENTIFIER": bundle_id,
        "AppIdentifierPrefix": RELEASE_TEAM + ".",
        "APP_GROUP_SIDESTORE": "group.com.SideStore.SideStore",
        "APP_GROUP_ALTSTORE": "group.com.rileytestut.AltStore",
    }
    def walk(value):
        if isinstance(value, str):
            result = re.sub(r"\$\(([^)]+)\)", lambda m: replacements[m[1]], value)
            if "$(" in result or "${" in result:
                raise ValueError("Unexpanded Xcode build setting: " + result)
            return result
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        return value
    data = walk(plistlib.loads(source.read_bytes()))
    groups = data.get("com.apple.security.application-groups", [])
    expected_groups = [replacements["APP_GROUP_SIDESTORE"], replacements["APP_GROUP_ALTSTORE"]]
    if groups != expected_groups:
        raise ValueError(f"Unexpected app-group configuration: {groups}")
    if not all(re.fullmatch(r"group\.[A-Za-z0-9.-]+", g) for g in groups):
        raise ValueError("Invalid app group")
    return data

def sign(bundle, source=None):
    args = ["codesign", "--force", "--sign", "-", "--timestamp=none"]
    if source is None:
        subprocess.run(args + [str(bundle)], check=True)
        return
    info = plistlib.loads((bundle / "Info.plist").read_bytes())
    requested = expand(source, info["CFBundleIdentifier"])
    with tempfile.TemporaryDirectory() as td:
        path = pathlib.Path(td) / "expanded.plist"
        path.write_bytes(plistlib.dumps(requested))
        subprocess.run(args + ["--entitlements", str(path), str(bundle)], check=True)
    output = subprocess.check_output(
        ["codesign", "-d", "--entitlements", ":-", str(bundle)], stderr=subprocess.PIPE
    )
    actual = plistlib.loads(output)
    for key, value in requested.items():
        if actual.get(key) != value:
            raise ValueError(f"{bundle.name}: signed entitlement mismatch: {key}")
    if "$(" in plistlib.dumps(actual).decode():
        raise ValueError(f"{bundle.name}: signature still contains an unresolved macro")
    print(f"Verified expanded signature: {bundle.name}")

def test_templates():
    for name, source in SOURCES.items():
        data = expand(source, "com.kdt.livecontainer" + ("." + name.split(".")[0] if name.endswith(".appex") else ""))
        assert data["com.apple.security.application-groups"] == [
            "group.com.SideStore.SideStore", "group.com.rileytestut.AltStore"
        ]
        assert "$(" not in plistlib.dumps(data).decode()
        print(f"Entitlement template passed: {name}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("app", nargs="?", type=pathlib.Path)
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    test_templates()
    if args.test:
        raise SystemExit(0)
    if not args.app:
        parser.error("an app bundle is required")
    app = args.app
    # Re-sign nested code from the inside out, exactly as in the previous package.
    nested = sorted((p for p in app.rglob("*") if p.suffix in (".framework", ".dylib")), key=lambda p: len(p.parts), reverse=True)
    for item in nested:
        sign(item)
    for item in sorted(app.rglob("*.appex"), key=lambda p: len(p.parts), reverse=True):
        if item.name not in SOURCES:
            raise ValueError(f"Unrecognized extension: {item.name}")
        sign(item, SOURCES[item.name])
    sign(app, SOURCES["LiveContainer.app"])
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    print("All package signatures and app-group values verified.")
