#!/usr/bin/env python3
import hashlib
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

import markdown

ADDON_ID = "service.subtitles.chinesesubtitles"
REPO_ID = "repository.chinesesubtitles"
DIST_DIR = Path("dist")
SITE_DIR = DIST_DIR / "kodi-repo"
ZIPS_DIR = SITE_DIR / "repo" / "zips"
PAGE = Path("scripts/index.html")
FOR_DEVELOPERS = ("开发", "许可")


def read_addon_version(addon_xml):
    import xml.etree.ElementTree as ET

    root = ET.parse(addon_xml).getroot()
    return root.attrib["version"]


def clean_site_dir():
    if SITE_DIR.exists():
        shutil.rmtree(SITE_DIR)
    ZIPS_DIR.mkdir(parents=True)


def copy_addon_zip():
    version = read_addon_version("addon.xml")
    zip_name = f"{ADDON_ID}-{version}.zip"
    source = DIST_DIR / zip_name
    if not source.exists():
        raise FileNotFoundError(f"Missing add-on zip: {source}")

    target_dir = ZIPS_DIR / ADDON_ID
    target_dir.mkdir(parents=True)
    shutil.copy2(source, target_dir / zip_name)
    # the repo listing shows these next to the zip before the add-on is
    # installed (Kodi wiki: each add-on dir should contain the <assets>)
    for asset in ("resources/icon.png", "resources/fanart.jpeg"):
        shutil.copy2(asset, target_dir / Path(asset).name)


def build_repository_zip():
    version = read_addon_version(Path(REPO_ID) / "addon.xml")
    zip_name = f"{REPO_ID}-{version}.zip"
    target_dir = ZIPS_DIR / REPO_ID
    target_dir.mkdir(parents=True)

    repo_zip = target_dir / zip_name
    with zipfile.ZipFile(repo_zip, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(Path(REPO_ID).rglob("*")):
            if path.is_file():
                archive.write(path, path.as_posix())
    shutil.copy2(repo_zip, SITE_DIR / zip_name)


def addon_xml_body(path):
    content = Path(path).read_text(encoding="utf-8-sig").strip()
    if content.startswith("<?xml"):
        content = content.split("?>", 1)[1].strip()
    return content


def write_addons_xml():
    body = "\n".join(
        [
            addon_xml_body("addon.xml"),
            addon_xml_body(Path(REPO_ID) / "addon.xml"),
        ]
    )
    content = '<?xml version="1.0" encoding="UTF-8"?>\n<addons>\n%s\n</addons>\n' % body
    addons_xml = ZIPS_DIR / "addons.xml"
    addons_xml.write_text(content, encoding="utf-8")

    digest = hashlib.md5(addons_xml.read_bytes()).hexdigest()
    (ZIPS_DIR / "addons.xml.md5").write_text(digest, encoding="utf-8")


def write_index_html():
    """The download page: the README's introduction, the zips, and its chapters
    for users, which open on a tap."""
    # this page is the download page: without the README's pointer to it
    readme = re.sub(r"\n也可以从\[下载页面\].*\n", "\n", Path("README.md").read_text(encoding="utf-8"))
    _, intro, *chapters = re.split(r"^#{1,2} ", readme, flags=re.MULTILINE)
    chapters = dict(chapter.split("\n", 1) for chapter in chapters)
    name, intro = intro.split("\n", 1)
    page = PAGE.read_text(encoding="utf-8")
    for key, value in {
            "NAME": name, "INTRO": render(intro),
            "VERSION": read_addon_version("addon.xml"),
            "REPO_ZIP": f"{REPO_ID}-{read_addon_version(Path(REPO_ID) / 'addon.xml')}.zip",
            "CHAPTERS": "\n".join(
                f"<details{' open' if title == '安装' else ''}><summary>{title}</summary>"
                f"<div>{render(text)}</div></details>"
                for title, text in chapters.items() if title not in FOR_DEVELOPERS)}.items():
        page = page.replace("{{%s}}" % key, value)
    (SITE_DIR / "index.html").write_text(page, encoding="utf-8")
    shutil.copy2("resources/icon.png", SITE_DIR / "icon.png")


def render(text):
    return markdown.markdown(text, extensions=["fenced_code", "sane_lists", "tables"])


def main():
    os.chdir(Path(__file__).resolve().parents[1])
    clean_site_dir()
    copy_addon_zip()
    build_repository_zip()
    write_addons_xml()
    write_index_html()
    print(f"Built Kodi repository at {SITE_DIR}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Failed to build Kodi repository: {exc}", file=sys.stderr)
        sys.exit(1)
