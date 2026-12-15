"""Automated Simplified Chinese APK build pipeline for Muv-Luv REMASTERED (Android).

Usage:
    python -m scripts.build_zh_apk ^
        --apk "Muv-Luv-REMASTERED-v1.2.43-full.apk" ^
        --cn-patch "MUV-LUV1.1" ^
        --output "build/Muv-Luv-REMASTERED-v1.2.43-zh.apk"
"""

from __future__ import annotations

import argparse
import io
import json
import struct
import time
import zipfile
from pathlib import Path
from typing import Dict, Optional

from .apk_patcher import (
    ORIENTATION_MAP,
    patch_apkvision_dex,
    patch_apkvision_libstub,
    patch_libstub_orientation,
    patch_main_gut_title_center,
    patch_manifest_black_theme,
    patch_manifest_orientation,
    patch_manifest_version_code,
    patch_native_fast_boot,
    patch_native_fix_pac_backtrace,
    patch_native_hide_cloud_icon,
    patch_native_hide_screen_bg,
    patch_native_version_string,
    patch_title_gut_layout,
    repack_apk,
    repack_inner_zip,
    sign_and_verify_apk,
    strip_gut_bg_widget,
    zipalign_apk,
)
from .cnpack import CnPack
from .egpack import KEY_EN, KEY_JP, parse_egpack
from .font_patcher import (
    FONT_CFG_ENTRIES,
    TARGET_FONT_ENTRY,
    build_pack00d_font_replacements,
    collect_cjk_chars,
    collect_subset_codepoints,
)
from .fpd_pack import (
    FpdArchive,
    SliceFile,
    derive_scramble_table,
    locate_apk_entry_data_range,
)
from .script_matcher import MuvLuvScriptMatcher, verify_patched_egpacks
from .ui_texture_patcher import (
    GUI_TEX_PREFIXES,
    TITLE_LINK_LABEL_OFFICIAL,
    TITLE_LINK_LABEL_PROJECT,
    build_pack_ui_replacements,
    iter_all_ui_texture_texts,
)
from .uistring_patcher import (
    ZH_BY_LABEL,
    build_zh_uistring_epk,
    patch_jp_uistring_lang_label,
)

SPEC_CONFIG_ENTRY = "root/assets/data_spec/config.json"
DEFAULT_OFFICIAL_SITE_URL = "https://github.com/RRRRUDDDD/Muv-Luv-Android-ZH"
DEFAULT_TITLE_VERSION_TEXT = "Ver 1.2.43 汉化移植 v1.1.0"
OFFICIAL_SITE_URL_LANG_KEYS = ("ja", "en", "zh", "fr", "it", "de", "es", "ko", "")
TITLE_GUT_H = "root/assets/data_spec/gui/layers/title_h.gut"
TITLE_GUT_V = "root/assets/data_spec/gui/layers/title_v.gut"
# Symmetric 4-column button centers around x=960 (336, 752, 1168, 1584) with zero overlap
TITLE_H_BUTTON_RECTS = {
    "_new_btn": (136, None),
    "_load_btn": (540, None),
    "extras_btn": (1028, None),
    "_option_btn": (1452, None),
    "excharsel_btn": (196, None),
    "jukebox_btn": (540, None),
    "theater_btn": (1008, None),
    "clearlist_btn": (1414, None),
}
CGVIEWER_GUT_PACK01D = (
    "root/assets/data_spec/gui/layers/cgviewer_h.gut",
    "root/assets/data_spec/gui/layers/cgviewer_v.gut",
)
CGVIEWER_GUT_PACK00D = (
    "root/assets/data/gui/layers/cgviewer_h.gut",
    "root/assets/data/gui/layers/cgviewer_v.gut",
)
MAIN_GUT_PACK01D = (
    "root/assets/data_spec/gui/layers/main_h.gut",
    "root/assets/data_spec/gui/layers/main_v.gut",
)
MAIN_GUT_PACK00D = (
    "root/assets/data/gui/layers/main_h.gut",
    "root/assets/data/gui/layers/main_v.gut",
)


def patch_spec_config_official_url(config_bytes: bytes, url: str) -> bytes:
    """Inject `official_site_url` language map into `root/assets/data_spec/config.json`."""
    cfg = json.loads(config_bytes.decode("utf-8-sig"))
    if not isinstance(cfg, dict):
        raise ValueError("Expected JSON object in config.json")
    cfg["official_site_url"] = {lang: url for lang in OFFICIAL_SITE_URL_LANG_KEYS}
    out_text = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    out_bytes = out_text.encode("utf-8")
    verified = json.loads(out_bytes.decode("utf-8"))
    if verified.get("official_site_url", {}).get("ja") != url:
        raise ValueError("Round-trip verification failed for config.json official_site_url")
    return out_bytes


def _locate_nested_stored_entry(
    apk_path: Path, outer_entry: str, inner_entry: str
) -> tuple[int, int]:
    """Return (absolute_offset_in_apk, size) for a STORED file inside a STORED sub-ZIP."""
    outer_off, outer_sz = locate_apk_entry_data_range(apk_path, outer_entry)
    with open(apk_path, "rb") as raw:
        sf = SliceFile(raw, outer_off, outer_sz)
        with zipfile.ZipFile(sf, "r") as zin:
            info = zin.getinfo(inner_entry)
            if info.compress_type != zipfile.ZIP_STORED:
                raise ValueError(f"Inner entry {inner_entry!r} is compressed; expected STORED")
            inner_hdr_off = info.header_offset
            inner_sz = info.file_size
        raw.seek(outer_off + inner_hdr_off)
        lh = raw.read(30)
        if lh[:4] != b"PK\x03\x04":
            raise ValueError(f"Invalid inner ZIP local header at {outer_off + inner_hdr_off:#x}")
        fn_len, ex_len = struct.unpack("<HH", lh[26:30])
        return outer_off + inner_hdr_off + 30 + fn_len + ex_len, inner_sz


def build_zh_apk(
    apk_path: Path,
    cn_patch_dir: Path,
    output_apk: Path,
    *,
    work_dir: Path = Path("build/work"),
    font_path: Optional[Path] = None,
    use_builtin_font: bool = False,
    target_lang: str = "en",
    orientation: str = "sensorLandscape",
    official_site_url: Optional[str] = DEFAULT_OFFICIAL_SITE_URL,
    version_text: Optional[str] = DEFAULT_TITLE_VERSION_TEXT,
    version_code: Optional[int] = None,
    hide_cloud_icon: bool = True,
    hide_screen_bg: bool = True,
    fast_boot: bool = True,
    subset_font: bool = True,
    strip_apkvision: bool = True,
    keystore_path: Optional[Path] = None,
    key_alias: str = "muvluvzh",
    key_pass: str = "muvluvzh",
    keep_temp: bool = False,
) -> None:
    t0 = time.perf_counter()
    apk_path = apk_path.resolve()
    cn_patch_dir = cn_patch_dir.resolve()
    output_apk = output_apk.resolve()
    work_dir = work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    cnpack_path = cn_patch_dir / "cnpack" if cn_patch_dir.is_dir() else cn_patch_dir
    if not cnpack_path.is_file():
        raise FileNotFoundError(f"PC patch `cnpack` not found at {cnpack_path}")

    print("[1/7] Reading libnative-activity.so & deriving FPD v2 scramble keystream...")
    with zipfile.ZipFile(apk_path, "r") as zf:
        so_bytes = zf.read("lib/arm64-v8a/libnative-activity.so")
        manifest_bytes = zf.read("AndroidManifest.xml")
    manifest_bytes, orig_version_code, target_version_code = patch_manifest_version_code(
        manifest_bytes,
        new_version_code=version_code,
        version_text=version_text,
    )
    scramble_table = derive_scramble_table(so_bytes)
    print(f"      Derived 65,536-byte keystream ({time.perf_counter() - t0:.1f}s)")

    print("[2/7] Unpacking PC Chinese patch (`cnpack`) & Android `pack00m.bin`...")
    cnpack = CnPack(cnpack_path)
    outer2_off, outer2_sz = locate_apk_entry_data_range(apk_path, "assets/assetpack2")
    with open(apk_path, "rb") as raw:
        with zipfile.ZipFile(SliceFile(raw, outer2_off, outer2_sz), "r") as z2:
            pack00m_bytes = z2.read("files/obb/pack00m.bin")
    arc_m = FpdArchive(io.BytesIO(pack00m_bytes), scramble_table)
    raw_egpacks = {n: arc_m.read_bytes(n) for n in arc_m.by_name if n.endswith(".egpack")}
    scr_xml_prefix = "root/assets/data_spec/adv/game/scr/"
    raw_xmls = {
        n: arc_m.read_bytes(n)
        for n in arc_m.by_name
        if n.startswith(scr_xml_prefix) and n.endswith(".xml") and "/" not in n[len(scr_xml_prefix):]
    }
    print(
        f"      Loaded {len(cnpack.index)} cnpack files, {len(raw_egpacks)} Android .egpack tables, "
        f"{len(raw_xmls)} script XMLs"
    )

    print(f"[3/7] Aligning PC Chinese scripts to Android .egpack (target_lang={target_lang})...")
    matcher = MuvLuvScriptMatcher(cnpack)
    patched_egpacks, summary = matcher.patch_all_egpacks(
        raw_egpacks, raw_xmls=raw_xmls, target_lang=target_lang
    )
    verify_patched_egpacks(raw_egpacks, patched_egpacks, summary, target_lang=target_lang)
    pct = summary.translated_story_rows * 100.0 / max(1, summary.total_story_rows)
    ex_pct = summary.exact_hash_rows * 100.0 / max(1, summary.total_story_rows)
    print(
        f"      Files: {summary.matched_files}/{summary.total_files} | "
        f"Story rows: {summary.translated_story_rows}/{summary.total_story_rows} ({pct:.2f}%, "
        f"exact hash {ex_pct:.2f}%, gap-aligned {summary.gap_aligned_rows}) | "
        f"Speakers: {summary.speaker_rows_translated}/{summary.speaker_rows_total} | "
        f"Theater: {summary.theater_rows_translated}/{summary.theater_rows_total}"
    )

    # Save match report JSON for inspection
    report_path = work_dir / "match_report.json"
    report_data = {
        "matched_files": summary.matched_files,
        "total_files": summary.total_files,
        "translated_story_rows": summary.translated_story_rows,
        "total_story_rows": summary.total_story_rows,
        "coverage_percent": round(pct, 2),
        "exact_hash_rows": summary.exact_hash_rows,
        "gap_aligned_rows": summary.gap_aligned_rows,
        "speaker_rows_translated": summary.speaker_rows_translated,
        "speaker_rows_total": summary.speaker_rows_total,
        "theater_rows_translated": summary.theater_rows_translated,
        "theater_rows_total": summary.theater_rows_total,
        "files": [r.__dict__ for r in summary.reports],
    }
    report_path.write_text(json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8")

    # Collect all CJK characters present in patched output (including UI strings & UI textures) for font verification
    patched_texts = []
    for name, b in patched_egpacks.items():
        epk = parse_egpack(b)
        is_staffroll = "__staffroll__" in name
        for r in range(len(epk.rows)):
            if target_lang in ("both", "jp") or is_staffroll:
                patched_texts.append(epk.get_field(r, KEY_JP))
            if target_lang in ("both", "en") or is_staffroll:
                patched_texts.append(epk.get_field(r, KEY_EN))

    # Localize UI & option strings (`uistring.epk`)
    uistring_replacements: Dict[str, bytes] = {}
    jp_epk_path = "root/assets/data/epk/uistring.epk"
    en_epk_path = "root/assets/data/locale/en/epk/uistring.epk"
    if jp_epk_path in arc_m.by_name and en_epk_path in arc_m.by_name:
        jp_uistring_raw = arc_m.read_bytes(jp_epk_path)
        en_uistring_raw = arc_m.read_bytes(en_epk_path)
        zh_uistring_bytes, ui_stats = build_zh_uistring_epk(
            jp_uistring_raw,
            en_uistring_raw,
            so_bytes,
        )
        if target_lang in ("both", "jp"):
            uistring_replacements[jp_epk_path] = zh_uistring_bytes
        else:
            uistring_replacements[jp_epk_path] = patch_jp_uistring_lang_label(
                jp_uistring_raw, so_bytes
            )
        if target_lang in ("both", "en"):
            uistring_replacements[en_epk_path] = zh_uistring_bytes
            for p_name in arc_m.by_name:
                if p_name.endswith("/epk/uistring.epk") and p_name not in uistring_replacements:
                    uistring_replacements[p_name] = zh_uistring_bytes
        if ui_stats["translated_entries"] != ui_stats["tracked_entries"]:
            raise ValueError(
                f"Incomplete uistring.epk localization: "
                f"{ui_stats['translated_entries']}/{ui_stats['tracked_entries']} "
                f"(missing={ui_stats.get('missing_labels', [])[:10]})"
            )
        print(
            f"      Localized uistring.epk ({ui_stats['translated_entries']}/{ui_stats['tracked_entries']} entries -> "
            f"{len(uistring_replacements)} EPK slots)"
        )
    else:
        ui_stats = {"translated_entries": 0, "tracked_entries": 0}

    title_link_label = (
        TITLE_LINK_LABEL_PROJECT if official_site_url else TITLE_LINK_LABEL_OFFICIAL
    )

    patched_texts.extend(ZH_BY_LABEL.values())
    patched_texts.extend(iter_all_ui_texture_texts(title_link_label=title_link_label))
    if version_text:
        patched_texts.append(version_text)
    cjk_cps = collect_cjk_chars(patched_texts)
    subset_keep_cps = collect_subset_codepoints(patched_texts) if subset_font else None

    pack00m_replacements = {**patched_egpacks, **uistring_replacements}

    chosen_font = font_path if font_path is not None else Path(r"C:\Windows\Fonts\Deng.ttf")

    print("[4/7] Rebuilding `pack00m.bin`, `pack01d.bin` (UI textures & config) & `assets/assetpack2`...")
    new_pack00m = work_dir / "pack00m.bin"
    rep_m, tot_m = arc_m.rebuild(new_pack00m, pack00m_replacements)
    ap2_replacements: Dict[str, Path] = {"files/obb/pack00m.bin": new_pack00m}
    new_pack01d = work_dir / "pack01d.bin"
    p01d_off, p01d_sz = _locate_nested_stored_entry(
        apk_path, "assets/assetpack2", "files/obb/pack01d.bin"
    )
    with open(apk_path, "rb") as raw:
        arc_1d = FpdArchive(SliceFile(raw, p01d_off, p01d_sz), scramble_table)
        ui_tex_1d_candidates = {
            n: arc_1d.read_bytes(n)
            for n in arc_1d.by_name
            if n.startswith(GUI_TEX_PREFIXES)
        }
        pack01d_replacements, ui_tex_1d_stats = build_pack_ui_replacements(
            ui_tex_1d_candidates,
            chosen_font,
            target_lang=target_lang,
            title_link_label=title_link_label,
        )
        print(
            f"      pack01d UI textures (EXTRA & UNLIMITED): rendered {ui_tex_1d_stats['rendered_stems']} variants -> "
            f"replaced {ui_tex_1d_stats['replaced_entries']} .webp entries"
        )
        if official_site_url:
            if SPEC_CONFIG_ENTRY not in arc_1d.by_name:
                raise KeyError(f"{SPEC_CONFIG_ENTRY!r} not found in pack01d.bin")
            pack01d_replacements[SPEC_CONFIG_ENTRY] = patch_spec_config_official_url(
                arc_1d.read_bytes(SPEC_CONFIG_ENTRY), official_site_url
            )
        if hide_screen_bg:
            for gut_entry in CGVIEWER_GUT_PACK01D:
                if gut_entry in arc_1d.by_name:
                    pack01d_replacements[gut_entry], _ = strip_gut_bg_widget(
                        arc_1d.read_bytes(gut_entry)
                    )
        if TITLE_GUT_H in arc_1d.by_name:
            pack01d_replacements[TITLE_GUT_H], _ = patch_title_gut_layout(
                arc_1d.read_bytes(TITLE_GUT_H), TITLE_H_BUTTON_RECTS
            )
        if TITLE_GUT_V in arc_1d.by_name:
            pack01d_replacements[TITLE_GUT_V], _ = patch_title_gut_layout(
                arc_1d.read_bytes(TITLE_GUT_V), {}
            )
        for gut_entry in MAIN_GUT_PACK01D:
            if gut_entry in arc_1d.by_name:
                pack01d_replacements[gut_entry], _ = patch_main_gut_title_center(
                    arc_1d.read_bytes(gut_entry)
                )
        rep_1d, tot_1d = arc_1d.rebuild(new_pack01d, pack01d_replacements)
    ap2_replacements["files/obb/pack01d.bin"] = new_pack01d
    if official_site_url:
        print(f"      Patched official_site_url -> {official_site_url}")
    if hide_screen_bg:
        print("      Cleared CG viewer outer background fill in pack01d.bin")
    print(f"      Rebuilt pack01d.bin ({rep_1d}/{tot_1d} entries replaced)")
    new_ap2 = work_dir / "assetpack2"
    ap2_extra_bytes = (
        {f"files/obb/check{target_version_code}.txt": b" "}
        if target_version_code != orig_version_code
        else None
    )
    repack_inner_zip(
        apk_path,
        "assets/assetpack2",
        new_ap2,
        ap2_replacements,
        extra_bytes=ap2_extra_bytes,
    )
    print(f"      Rebuilt pack00m.bin ({rep_m}/{tot_m} entries replaced) -> assetpack2")

    print("[5/7] Patching fonts & UI textures in `pack00d.bin` & rebuilding `assets/assetpack1`...")
    p00d_off, p00d_sz = _locate_nested_stored_entry(apk_path, "assets/assetpack1", "files/obb/pack00d.bin")
    new_pack00d = work_dir / "pack00d.bin"
    with open(apk_path, "rb") as raw:
        arc_d = FpdArchive(SliceFile(raw, p00d_off, p00d_sz), scramble_table)
        orig_cfgs = {name: arc_d.read_bytes(name) for name in FONT_CFG_ENTRIES if name in arc_d.by_name}
        builtin_font = arc_d.read_bytes(TARGET_FONT_ENTRY)
        font_replacements, font_report = build_pack00d_font_replacements(
            orig_cfgs,
            builtin_font,
            cjk_cps,
            custom_font_path=font_path,
            use_builtin_only=use_builtin_font,
            target_lang=target_lang,
            subset_keep_cps=subset_keep_cps,
        )
        cov_pct = font_report.covered_cjk * 100.0 / max(1, font_report.total_cjk)
        print(
            f"      Font: {font_report.font_label} | "
            f"CJK coverage: {font_report.covered_cjk}/{font_report.total_cjk} ({cov_pct:.2f}%)"
        )
        if font_report.missing_sample:
            print(f"      Missing glyphs sample: {font_report.missing_sample}")
        if not use_builtin_font and font_report.covered_cjk != font_report.total_cjk:
            raise ValueError(
                f"Font {font_report.font_label} is missing "
                f"{font_report.total_cjk - font_report.covered_cjk} CJK glyph(s): "
                f"{font_report.missing_sample!r}"
            )

        ui_tex_candidates = {
            n: arc_d.read_bytes(n) for n in arc_d.by_name if n.startswith(GUI_TEX_PREFIXES)
        }
        ui_tex_replacements, ui_tex_stats = build_pack_ui_replacements(
            ui_tex_candidates,
            chosen_font,
            target_lang=target_lang,
            title_link_label=title_link_label,
        )
        print(
            f"      pack00d UI textures: rendered {ui_tex_stats['rendered_stems']} variants -> "
            f"replaced {ui_tex_stats['replaced_entries']} .webp entries"
        )
        pack00d_replacements = {**font_replacements, **ui_tex_replacements}
        if hide_screen_bg:
            for gut_entry in CGVIEWER_GUT_PACK00D:
                if gut_entry in arc_d.by_name:
                    pack00d_replacements[gut_entry], _ = strip_gut_bg_widget(
                        arc_d.read_bytes(gut_entry)
                    )
            print("      Cleared CG viewer outer background fill in pack00d.bin")
        for gut_entry in MAIN_GUT_PACK00D:
            if gut_entry in arc_d.by_name:
                pack00d_replacements[gut_entry], _ = patch_main_gut_title_center(
                    arc_d.read_bytes(gut_entry)
                )
        rep_d, tot_d = arc_d.rebuild(new_pack00d, pack00d_replacements)
    new_ap1 = work_dir / "assetpack1"
    repack_inner_zip(apk_path, "assets/assetpack1", new_ap1, {"files/obb/pack00d.bin": new_pack00d})
    print(f"      Rebuilt pack00d.bin ({rep_d}/{tot_d} entries replaced) -> assetpack1 ({time.perf_counter() - t0:.1f}s)")

    print("[6/7] Repacking APK...")
    byte_replacements: Dict[str, bytes] = {}
    with zipfile.ZipFile(apk_path, "r") as zf:
        native_bytes = so_bytes
        native_modified = False
        native_bytes, n_pac = patch_native_fix_pac_backtrace(native_bytes)
        if n_pac:
            native_modified = True
            print(f"      Disabled PAC-unsafe NDK _Unwind_Backtrace in libnative-activity.so ({n_pac} edits)")
        if hide_cloud_icon:
            native_bytes, n_cloud = patch_native_hide_cloud_icon(native_bytes)
            native_modified = True
            print(f"      Hid title cloud-save icon in libnative-activity.so ({n_cloud} edits)")
        if hide_screen_bg:
            native_bytes, n_bg = patch_native_hide_screen_bg(native_bytes)
            native_modified = True
            print(f"      Hid outer-screen background fill in libnative-activity.so ({n_bg} edit)")
        if fast_boot:
            native_bytes, n_boot = patch_native_fast_boot(native_bytes)
            native_modified = True
            print(
                f"      Enabled fast boot & black-screen startup (skip logo/white flash, vib.txt, "
                f"patch/account/billing checks, boot menu & shorten title fade) in libnative-activity.so ({n_boot} edits)"
            )
        if version_text:
            native_bytes, n_ver = patch_native_version_string(native_bytes, version_text)
            native_modified = True
            print(f"      Patched title version string -> {version_text!r} ({n_ver} edits)")
        if native_modified:
            byte_replacements["lib/arm64-v8a/libnative-activity.so"] = native_bytes
        manifest_modified = target_version_code != orig_version_code
        if manifest_modified:
            print(
                f"      Bumped AndroidManifest.xml versionCode {orig_version_code} -> {target_version_code} "
                f"(+ files/obb/check{target_version_code}.txt for in-place OBB refresh)"
            )
        if fast_boot:
            manifest_bytes, n_theme = patch_manifest_black_theme(manifest_bytes)
            if n_theme:
                manifest_modified = True
                print(f"      Switched AndroidManifest.xml launch theme to Theme.Black.NoTitleBar.Fullscreen ({n_theme} activities)")
        stub_bytes: Optional[bytes] = None
        if orientation != "unspecified":
            orient_val = ORIENTATION_MAP[orientation]
            manifest_bytes, n_orient = patch_manifest_orientation(manifest_bytes, orient_val)
            manifest_modified = True
            print(f"      Locked AndroidManifest.xml screenOrientation={orientation} ({orient_val}) on {n_orient} activities")
            if "lib/arm64-v8a/libstub.so" in zf.namelist():
                stub_bytes, n_stub_orient = patch_libstub_orientation(
                    zf.read("lib/arm64-v8a/libstub.so"), orient_val
                )
                byte_replacements["lib/arm64-v8a/libstub.so"] = stub_bytes
                print(f"      Locked libstub.so setRequestedOrientation={orientation} ({orient_val}) at {n_stub_orient} call sites")
        if manifest_modified:
            byte_replacements["AndroidManifest.xml"] = manifest_bytes
        if strip_apkvision:
            if "lib/arm64-v8a/libstub.so" in zf.namelist():
                src_stub = stub_bytes if stub_bytes is not None else zf.read("lib/arm64-v8a/libstub.so")
                p_so, n_so = patch_apkvision_libstub(src_stub)
                byte_replacements["lib/arm64-v8a/libstub.so"] = p_so
                print(f"      Applied ApkVision patch to libstub.so ({n_so} edits)")
            if "classes2.dex" in zf.namelist():
                p_dex, n_dex = patch_apkvision_dex(zf.read("classes2.dex"))
                byte_replacements["classes2.dex"] = p_dex
                print(f"      Applied ApkVision patch to classes2.dex ({n_dex} edits)")

    unsigned_apk = work_dir / "unsigned.apk"
    repack_apk(
        apk_path,
        unsigned_apk,
        file_replacements={
            "assets/assetpack1": new_ap1,
            "assets/assetpack2": new_ap2,
        },
        byte_replacements=byte_replacements,
    )

    print("[7/7] Running zipalign & apksigner...")
    aligned_apk = work_dir / "aligned.apk"
    zipalign_apk(unsigned_apk, aligned_apk)
    ks_path = keystore_path if keystore_path is not None else (work_dir / "muvluv_zh.keystore")
    verify_out = sign_and_verify_apk(
        aligned_apk,
        output_apk,
        keystore_path=ks_path,
        alias=key_alias,
        password=key_pass,
    )
    print(f"      Signature verification:\n      " + verify_out.replace("\n", "\n      "))

    if not keep_temp:
        for tmp in (new_pack00m, new_pack01d, new_ap2, new_pack00d, new_ap1, unsigned_apk, aligned_apk):
            if tmp.exists():
                tmp.unlink()

    elapsed = time.perf_counter() - t0
    size_mb = output_apk.stat().st_size / (1024 * 1024)
    print(f"\nDone! Output APK: {output_apk} ({size_mb:.1f} MiB) in {elapsed:.1f}s")
    print(f"Match report saved to: {report_path}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build Simplified Chinese Android APK for Muv-Luv REMASTERED from PC MUV-LUV1.1 patch."
    )
    parser.add_argument("--apk", type=Path, required=True, help="Path to original Muv-Luv REMASTERED APK")
    parser.add_argument(
        "--cn-patch", type=Path, required=True, help="Path to MUV-LUV1.1 directory (or cnpack file)"
    )
    parser.add_argument("--output", type=Path, required=True, help="Path to output signed Chinese APK")
    parser.add_argument("--work-dir", type=Path, default=Path("build/work"), help="Temporary build directory")
    parser.add_argument(
        "--font",
        type=Path,
        default=None,
        help="Optional custom .ttf/.otf Simplified Chinese font (default: auto-detect system font)",
    )
    parser.add_argument(
        "--builtin-font",
        action="store_true",
        help="Use the game's built-in FOTC-ARDABIAOSONGGBHEAVY.otf instead of embedding a system font",
    )
    parser.add_argument(
        "--target-lang",
        choices=("both", "jp", "en"),
        default="en",
        help="Which in-game language slot(s) to replace with Simplified Chinese (default: en, preserving Japanese)",
    )
    parser.add_argument(
        "--orientation",
        choices=("sensorLandscape", "landscape", "userLandscape", "unspecified"),
        default="sensorLandscape",
        help="Lock AndroidManifest screenOrientation (default: sensorLandscape)",
    )
    parser.add_argument(
        "--official-url",
        default=DEFAULT_OFFICIAL_SITE_URL,
        help=(
            "Override title-screen link URL in config.json and label button as '项目主页' "
            f"(default: {DEFAULT_OFFICIAL_SITE_URL}; pass empty string to keep original URL and '官方网站' label)"
        ),
    )
    parser.add_argument(
        "--version-text",
        default=DEFAULT_TITLE_VERSION_TEXT,
        help=(
            "Override bottom-right title version string "
            f"(default: {DEFAULT_TITLE_VERSION_TEXT!r}; pass empty string to keep original)"
        ),
    )
    parser.add_argument(
        "--version-code",
        type=int,
        default=None,
        help=(
            "Override AndroidManifest.xml android:versionCode (default: auto-bump from --version-text "
            "so in-place APK upgrades trigger DataExtractor to refresh files/obb/pack*.bin)"
        ),
    )
    parser.add_argument(
        "--keep-cloud-icon",
        action="store_true",
        help="Keep the title-screen cloud-save icon instead of hiding it",
    )
    parser.add_argument(
        "--keep-screen-bg",
        action="store_true",
        help="Keep the decorative background fill outside the game viewport instead of pure black",
    )
    parser.add_argument(
        "--keep-boot-logos",
        action="store_true",
        help="Keep boot logo movie and Ages/Caution splash waits instead of skipping them for fast boot",
    )
    parser.add_argument(
        "--no-font-subset",
        action="store_true",
        help="Embed the full system TTF font without subsetting (larger APK and slower startup)",
    )
    parser.add_argument(
        "--keep-apkvision",
        action="store_true",
        help="Keep ApkVision popup/loader hooks in libstub.so & classes2.dex (stripped by default)",
    )
    parser.add_argument(
        "--strip-apkvision",
        action="store_true",
        help="(Deprecated; now enabled by default) Strip ApkVision popup/loader hooks",
    )
    parser.add_argument("--keystore", type=Path, default=None, help="Optional PKCS12/JKS keystore for signing")
    parser.add_argument("--key-alias", default="muvluvzh", help="Keystore alias (default: muvluvzh)")
    parser.add_argument("--key-pass", default="muvluvzh", help="Keystore & key password (default: muvluvzh)")
    parser.add_argument("--keep-temp", action="store_true", help="Keep intermediate build files in --work-dir")

    args = parser.parse_args()
    build_zh_apk(
        apk_path=args.apk,
        cn_patch_dir=args.cn_patch,
        output_apk=args.output,
        work_dir=args.work_dir,
        font_path=args.font,
        use_builtin_font=args.builtin_font,
        target_lang=args.target_lang,
        orientation=args.orientation,
        official_site_url=args.official_url or None,
        version_text=args.version_text or None,
        version_code=args.version_code,
        hide_cloud_icon=not args.keep_cloud_icon,
        hide_screen_bg=not args.keep_screen_bg,
        fast_boot=not args.keep_boot_logos,
        subset_font=not args.no_font_subset,
        strip_apkvision=not args.keep_apkvision,
        keystore_path=args.keystore,
        key_alias=args.key_alias,
        key_pass=args.key_pass,
        keep_temp=args.keep_temp,
    )


if __name__ == "__main__":
    main()
