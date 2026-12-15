"""Streaming APK / nested assetpack repacker, zipalign, and apksigner wrapper.

Also supports optional programmatic ApkVision popup removal (matching the
`vision` -> `loader` string rename + 3 ARM64 RET patches on `libstub.so` and
`classes2.dex` with DEX SHA-1/Adler32 header recalculation).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Dict, Optional, Tuple

# Known ARM64 ad/popup & loader-service entrypoint offsets in ApkVision libstub.so (v1.2.43):
# 0x84654 = androidx/loader/app/services/l.j(Object), 0x91748 = sVMbOPAtE$1.run,
# 0x93698 = sVMbOPAtE.krjUyALI, 0x9486C = YnLbgyrEk.vPoUAvVoP
_LIBSTUB_RET_OFFSETS = (0x84654, 0x91748, 0x93698, 0x9486C)
_ARM64_RET = b"\xc0\x03\x5f\xd6"
_ARM64_RET_ZERO = b"\x00\x00\x80\x52\xc0\x03\x5f\xd6"  # MOVZ W0, #0; RET
_ARM64_RET_ONE = b"\x20\x00\x80\x52\xc0\x03\x5f\xd6"  # MOVZ W0, #1; RET
_ARM64_RET_FIVE = b"\xa0\x00\x80\x52\xc0\x03\x5f\xd6"  # MOVZ W0, #5 (_URC_END_OF_STACK); RET
_ARM64_NOP = b"\x1f\x20\x03\xd5"
_ZIP64_LIMIT = 0xFFFFFFFF

_SYM_CLOUD_ON_SETUP = "_ZN6bxgame5menus5Title12CloudWidget_8onSetup_Ev"
_SYM_CLOUD_ON_CLICK = "_ZN6bxgame5menus5Title12CloudWidget_11CloudButton16onButtonClicked_EhRKN6ginger5GgQIDEii"
_SYM_SCREEN_ON_SETUP = "_ZN6bxgame5menus6Screen7onSetupEv"
_SYM_GET_PLATFORM_MODE = "_ZNK6bxgame12GameInstance15getPlatformModeEv"
_SYM_COMPONENT_SHOW = "_ZN6bxgame10components9Component4showEv"
_SYM_COMPONENT_HIDE = "_ZN6bxgame10components9Component4hideEv"
_SYM_SUBFRAME_LOGO_UPDATE = "_ZN5smash2fw5frame4logo12SubFrameLogo8onUpdateEf"
_SYM_SUBFRAME_LOGO_CHECK_KEY = "_ZN5smash2fw5frame4logo12SubFrameLogo15checkProductKeyEv"
_SYM_BOOT_LOGO_ON_DRAW = "_ZN5smash2fw5frame15BootLogoManager6onDrawEv"
_SYM_HID_LOAD_VIBRATE = "_ZN5smash2fw2io3hid3Hid23loadResidentVibrateDataEv"
_SYM_MAINFRAME_ON_UPDATE = "_ZN5smash2fw5frame9MainFrame8onUpdateEf"
_SYM_WAITING_MARK_DISAPPEAR = "_ZN5smash2fw5frame11WaitingMark9disappearEb"
_SYM_SPEC_HAS_PURCHASE = "_ZNK6bxgame10SpecConfig19hasPurchaseItemPackEv"
_SYM_PURCHASE_GET_BOUGHT = (
    "_ZNK6bxgame8purchase15PurchaseManager21getItemPackBoughtFlagE"
    "RKNSt6__ndk112basic_stringIcNS2_11char_traitsIcEENS2_9allocatorIcEEEE"
)
_SYM_BOOT_UPDATE_VIEW = "_ZN6bxgame5views4Boot12onUpdateViewEf"
_SYM_MENU_LOAD = "_ZN6bxgame5menus11MenuManager8loadMenuEPKcb"
_SYM_VIEW_CHANGE = "_ZN5smash2fw4view7Service10changeViewEPKc"
_SYM_SAVEDATA_IS_WORKING = "_ZNK6bxgame8savedata11Requestable16isRequestWorkingEv"
_SYM_TITLE_UPDATE_VIEW = "_ZN6bxgame5views9TitleView12onUpdateViewEf"
_SYM_MENU_FADE_IN = "_ZN6bxgame5menus11MenuManager6fadeInEfiii"
_SYM_MAINFRAME_GET_VERSION = "_ZNK5smash2fw5frame9MainFrame16getVersionStringEv"
_SYM_MAINFRAME_REMAKE_VERSION = "_ZN5smash2fw5frame9MainFrame19remakeVersionStringEv"
_SYM_DEBUG_BACKTRACE = "_ZN2eg11egDebugging9backtraceEPPvii"
_SYM_CAPTURE_BACKTRACE = "egCaptureBacktrace"

# Android ActivityInfo.screenOrientation constants
ORIENTATION_MAP: Dict[str, int] = {
    "unspecified": -1,
    "landscape": 0,
    "sensorLandscape": 6,
    "userLandscape": 11,
}
_ANDROID_ATTR_THEME = 0x01010000
_ANDROID_ATTR_SCREEN_ORIENTATION = 0x0101001E
_ANDROID_ATTR_VERSION_CODE = 0x0101021B
_ANDROID_STYLE_THEME_NO_TITLE_FULLSCREEN = 0x01030007
_ANDROID_STYLE_THEME_BLACK_NO_TITLE_FULLSCREEN = 0x0103000A


def derive_version_code(base_version_code: int, version_text: Optional[str]) -> int:
    """Derive a deterministic, strictly higher `android:versionCode` from a `vX.Y.Z` tag.

    `com.android.support.DataExtractor.ExtractData()` skips re-extracting `assets/assetpack*`
    into `files/obb/pack*.bin` whenever `versionName` and `versionCode` both match the
    previously installed APK. Bumping `versionCode` per release forces in-place APK upgrades
    to refresh `pack*.bin` without requiring uninstall or data wipe.
    """
    if version_text:
        m = re.search(
            r"(?:^|[^0-9A-Za-z])v(\d+)\.(\d+)\.(\d+)(?:$|[^0-9A-Za-z])",
            version_text,
            re.IGNORECASE,
        )
        if m:
            offset = int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3))
            if offset > 0:
                return base_version_code + offset
    return base_version_code + 1


def patch_manifest_version_code(
    manifest_bytes: bytes,
    new_version_code: Optional[int] = None,
    version_text: Optional[str] = None,
) -> Tuple[bytes, int, int]:
    """In-place patch `android:versionCode` in binary AXML AndroidManifest.xml.

    Returns `(patched_bytes, old_version_code, applied_version_code)`.
    """
    if len(manifest_bytes) < 8 or struct.unpack_from("<H", manifest_bytes, 0)[0] != 0x0003:
        raise ValueError("Invalid binary AndroidManifest.xml (expected RES_XML_TYPE 0x0003)")

    buf = bytearray(manifest_bytes)
    total_size = struct.unpack_from("<I", buf, 4)[0]
    pos = struct.unpack_from("<H", buf, 2)[0]
    vc_str_idx: Optional[int] = None

    while pos + 8 <= min(len(buf), total_size):
        ctype, chdr, csize = struct.unpack_from("<HHI", buf, pos)
        if csize < 8 or pos + csize > len(buf):
            break
        if ctype == 0x0180:  # RES_XML_RESOURCE_MAP_TYPE
            n_ids = (csize - chdr) // 4
            for i in range(n_ids):
                rid = struct.unpack_from("<I", buf, pos + chdr + i * 4)[0]
                if rid == _ANDROID_ATTR_VERSION_CODE:
                    vc_str_idx = i
                    break
        elif ctype == 0x0102 and vc_str_idx is not None:  # RES_XML_START_ELEMENT_TYPE
            body = pos + chdr
            attr_start, attr_size, attr_count = struct.unpack_from("<HHH", buf, body + 8)
            a_pos = body + attr_start
            for _ in range(attr_count):
                a_name = struct.unpack_from("<i", buf, a_pos + 4)[0]
                if a_name == vc_str_idx:
                    _sz, _r0, dtype, old_val = struct.unpack_from("<HBBi", buf, a_pos + 12)
                    if dtype not in (0x10, 0x11):
                        raise ValueError(f"Unexpected android:versionCode TypedValue type {dtype:#x}")
                    target = (
                        new_version_code
                        if new_version_code is not None
                        else derive_version_code(old_val, version_text)
                    )
                    if not (1 <= target <= 0x7FFFFFFF):
                        raise ValueError(f"android:versionCode out of signed 32-bit range: {target}")
                    struct.pack_into("<HBBi", buf, a_pos + 12, 8, 0, 0x10, target)
                    return bytes(buf), old_val, target
                a_pos += attr_size
        pos += csize

    raise ValueError("`android:versionCode` attribute not found in AndroidManifest.xml")


def patch_manifest_orientation(manifest_bytes: bytes, orientation: int = 6) -> Tuple[bytes, int]:
    """In-place patch `android:screenOrientation` attributes in binary AXML AndroidManifest.xml."""
    if len(manifest_bytes) < 8 or struct.unpack_from("<H", manifest_bytes, 0)[0] != 0x0003:
        raise ValueError("Invalid binary AndroidManifest.xml (expected RES_XML_TYPE 0x0003)")

    buf = bytearray(manifest_bytes)
    total_size = struct.unpack_from("<I", buf, 4)[0]
    pos = struct.unpack_from("<H", buf, 2)[0]
    orient_str_idx: Optional[int] = None
    patched = 0

    while pos + 8 <= min(len(buf), total_size):
        ctype, chdr, csize = struct.unpack_from("<HHI", buf, pos)
        if csize < 8 or pos + csize > len(buf):
            break
        if ctype == 0x0180:  # RES_XML_RESOURCE_MAP_TYPE
            n_ids = (csize - chdr) // 4
            for i in range(n_ids):
                rid = struct.unpack_from("<I", buf, pos + chdr + i * 4)[0]
                if rid == _ANDROID_ATTR_SCREEN_ORIENTATION:
                    orient_str_idx = i
                    break
        elif ctype == 0x0102 and orient_str_idx is not None:  # RES_XML_START_ELEMENT_TYPE
            body = pos + chdr
            attr_start, attr_size, attr_count = struct.unpack_from("<HHH", buf, body + 8)
            a_pos = body + attr_start
            for _ in range(attr_count):
                a_name = struct.unpack_from("<i", buf, a_pos + 4)[0]
                if a_name == orient_str_idx:
                    # TypedValue: size(u16)=8, res0(u8)=0, dataType(u8)=0x10 (INT_DEC), data(i32)
                    struct.pack_into("<HBBi", buf, a_pos + 12, 8, 0, 0x10, orientation)
                    patched += 1
                a_pos += attr_size
        pos += csize

    return bytes(buf), patched


def patch_manifest_black_theme(manifest_bytes: bytes) -> Tuple[bytes, int]:
    """In-place patch `android:theme` from `Theme.NoTitleBar.Fullscreen` to `Theme.Black.NoTitleBar.Fullscreen`.

    On Android 12+ (API 31+), `Theme.NoTitleBar.Fullscreen` (0x01030007) uses a StateListDrawable
    for `windowBackground`, which can cause OEM SplashScreens to flash white in light mode.
    Switching to `Theme.Black.NoTitleBar.Fullscreen` (0x0103000A) guarantees a solid `#FF000000`
    black launch window with zero structural AXML changes.
    """
    if len(manifest_bytes) < 8 or struct.unpack_from("<H", manifest_bytes, 0)[0] != 0x0003:
        raise ValueError("Invalid binary AndroidManifest.xml (expected RES_XML_TYPE 0x0003)")

    buf = bytearray(manifest_bytes)
    total_size = struct.unpack_from("<I", buf, 4)[0]
    pos = struct.unpack_from("<H", buf, 2)[0]
    theme_str_idx: Optional[int] = None
    patched = 0

    while pos + 8 <= min(len(buf), total_size):
        ctype, chdr, csize = struct.unpack_from("<HHI", buf, pos)
        if csize < 8 or pos + csize > len(buf):
            break
        if ctype == 0x0180:  # RES_XML_RESOURCE_MAP_TYPE
            n_ids = (csize - chdr) // 4
            for i in range(n_ids):
                rid = struct.unpack_from("<I", buf, pos + chdr + i * 4)[0]
                if rid == _ANDROID_ATTR_THEME:
                    theme_str_idx = i
                    break
        elif ctype == 0x0102 and theme_str_idx is not None:  # RES_XML_START_ELEMENT_TYPE
            body = pos + chdr
            attr_start, attr_size, attr_count = struct.unpack_from("<HHH", buf, body + 8)
            a_pos = body + attr_start
            for _ in range(attr_count):
                a_name = struct.unpack_from("<i", buf, a_pos + 4)[0]
                if a_name == theme_str_idx:
                    _sz, _r0, dtype, dval = struct.unpack_from("<HBBI", buf, a_pos + 12)
                    if dtype == 0x01 and dval == _ANDROID_STYLE_THEME_NO_TITLE_FULLSCREEN:
                        struct.pack_into(
                            "<HBBI", buf, a_pos + 12, 8, 0, 0x01, _ANDROID_STYLE_THEME_BLACK_NO_TITLE_FULLSCREEN
                        )
                        patched += 1
                a_pos += attr_size
        pos += csize

    return bytes(buf), patched


def patch_libstub_orientation(data: bytes, orientation: int = 6) -> Tuple[bytes, int]:
    """Patch Dex2C `setRequestedOrientation(int)` call sites in `libstub.so` to lock orientation."""
    if orientation < 0 or orientation > 0xFFFF:
        return data, 0
    target = data.find(b"setRequestedOrientation\x00")
    if target < 0:
        return data, 0

    buf = bytearray(data)
    target_page = target & ~0xFFF
    target_lo = target & 0xFFF
    # ARM64: MOVZ W8, #orientation -> 0x52800008 | (orientation << 5)
    movz_w8 = 0x52800008 | ((orientation & 0xFFFF) << 5)
    patched = 0

    for off in range(0, len(buf) - 0x38, 4):
        insn = struct.unpack_from("<I", buf, off)[0]
        if (insn & 0x9F000000) != 0x90000000:  # ADRP
            continue
        immlo = (insn >> 29) & 3
        immhi = (insn >> 5) & 0x7FFFF
        imm = (immhi << 2) | immlo
        if imm & 0x100000:
            imm -= 0x200000
        if ((off & ~0xFFF) + (imm << 12)) != target_page:
            continue
        rd = insn & 0x1F
        found_add = False
        for j in range(1, 8):
            i2 = struct.unpack_from("<I", buf, off + j * 4)[0]
            if (i2 & 0xFF800000) == 0x91000000 and ((i2 >> 5) & 0x1F) == rd and ((i2 >> 10) & 0xFFF) == target_lo:
                found_add = True
                break
        if not found_add:
            continue
        mov_off = off + 0x30
        cur = struct.unpack_from("<I", buf, mov_off)[0]
        # Match MOVN W8, #imm (0x12800008) or MOVZ W8, #imm (0x52800008)
        if (cur & 0xFFE0001F) in (0x12800008, 0x52800008):
            struct.pack_into("<I", buf, mov_off, movz_w8)
            patched += 1

    return bytes(buf), patched


def _parse_arm64_elf_symbols(data: bytes):
    """Parse PT_LOAD mappings, `.dynsym` definitions, and `.rela.plt` entries from a 64-bit ELF."""
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise ValueError("Invalid 64-bit little-endian ELF binary (libnative-activity.so)")

    e_phoff, e_shoff = struct.unpack_from("<QQ", data, 32)
    e_phent, e_phnum, e_shent, e_shnum, e_shstr = struct.unpack_from("<HHHHH", data, 54)
    secs = [
        struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shent)
        for i in range(e_shnum)
    ]
    shstr_off = secs[e_shstr][4]

    def _cstr(base: int, idx: int) -> str:
        end = data.index(b"\x00", base + idx)
        return data[base + idx : end].decode("utf-8", errors="replace")

    sec_map = {_cstr(shstr_off, s[0]): s for s in secs}
    loads = []
    for i in range(e_phnum):
        p_type, _flags, p_off, p_vaddr, _paddr, p_filesz, _memsz, _align = struct.unpack_from(
            "<IIQQQQQQ", data, e_phoff + i * e_phent
        )
        if p_type == 1:
            loads.append((p_vaddr, p_off, p_filesz))

    def _v2f(va: int) -> int:
        for pv, po, ps in loads:
            if pv <= va < pv + ps:
                return po + (va - pv)
        raise ValueError(f"Virtual address {va:#x} not mapped in PT_LOAD")

    ds = sec_map[".dynsym"]
    dynstr_off = secs[ds[6]][4]
    dyn_names = []
    sym_defs: Dict[str, Tuple[int, int]] = {}
    for pos in range(ds[4], ds[4] + ds[5], ds[9]):
        st_name, _info, _other, _shndx, st_value, st_size = struct.unpack_from("<IBBHQQ", data, pos)
        name = _cstr(dynstr_off, st_name)
        dyn_names.append(name)
        if st_value:
            sym_defs[name] = (st_value, st_size)

    plt_by_name: Dict[str, int] = {}
    rp = sec_map[".rela.plt"]
    plt = sec_map[".plt"]
    for idx, pos in enumerate(range(rp[4], rp[4] + rp[5], rp[9])):
        _r_off, r_info, _r_add = struct.unpack_from("<QQq", data, pos)
        sym_name = dyn_names[r_info >> 32]
        plt_by_name[sym_name] = plt[3] + 32 + idx * 16

    return _v2f, sym_defs, plt_by_name


def patch_native_hide_cloud_icon(data: bytes) -> Tuple[bytes, int]:
    """Hide the title-screen cloud-save icon and disable its click handler in `libnative-activity.so`.

    Redirects every `Component::show()` branch/call inside
    `bxgame::menus::Title::CloudWidget_::onSetup_()` to `Component::hide()`,
    keeping the widget and all platform child buttons (`ios`/`android`/`wdv`)
    cleanly initialized yet hidden and non-interactive, and stubs
    `CloudWidget_::CloudButton::onButtonClicked_()` with ARM64 `RET`.
    """
    _v2f, sym_defs, plt_by_name = _parse_arm64_elf_symbols(data)

    for req in (_SYM_CLOUD_ON_SETUP, _SYM_CLOUD_ON_CLICK):
        if req not in sym_defs:
            raise ValueError(f"Required symbol {req} not found in libnative-activity.so")
    for req in (_SYM_COMPONENT_SHOW, _SYM_COMPONENT_HIDE):
        if req not in plt_by_name:
            raise ValueError(f"Required PLT entry {req} not found in libnative-activity.so")

    setup_va, setup_sz = sym_defs[_SYM_CLOUD_ON_SETUP]
    click_va, click_sz = sym_defs[_SYM_CLOUD_ON_CLICK]
    show_plt = plt_by_name[_SYM_COMPONENT_SHOW]
    hide_plt = plt_by_name[_SYM_COMPONENT_HIDE]

    buf = bytearray(data)
    setup_fo = _v2f(setup_va)
    patched = 0

    for off in range(0, setup_sz, 4):
        pc = setup_va + off
        insn = struct.unpack_from("<I", buf, setup_fo + off)[0]
        op = insn & 0xFC000000
        if op not in (0x14000000, 0x94000000):  # B / BL
            continue
        imm26 = insn & 0x3FFFFFF
        if imm26 & 0x2000000:
            imm26 -= 0x4000000
        if pc + (imm26 << 2) != show_plt:
            continue
        new_delta = (hide_plt - pc) >> 2
        if not (-0x2000000 <= new_delta < 0x2000000):
            raise ValueError(f"Branch delta out of ARM64 B/BL range at {pc:#x}")
        struct.pack_into("<I", buf, setup_fo + off, op | (new_delta & 0x3FFFFFF))
        patched += 1

    if patched == 0:
        raise ValueError("No Component::show() call sites found in CloudWidget_::onSetup_()")

    if click_sz >= 4:
        click_fo = _v2f(click_va)
        buf[click_fo : click_fo + 4] = _ARM64_RET
        patched += 1

    return bytes(buf), patched


def patch_native_hide_screen_bg(data: bytes) -> Tuple[bytes, int]:
    """Hide the outer-screen decorative background widget in `bxgame::menus::Screen::onSetup()`.

    In the original engine, `Screen::onSetup()` hides its `"bg"` widget only on PC
    (`GameInstance::getPlatformMode() == 1`), leaving a pink/blue decorative fill
    outside the game viewport on mobile devices. NOP-ing the `B.NE` guard makes
    `bg_.hide()` always execute so areas outside the game frame stay pure black.
    """
    _v2f, sym_defs, plt_by_name = _parse_arm64_elf_symbols(data)

    if _SYM_SCREEN_ON_SETUP not in sym_defs:
        raise ValueError(f"Required symbol {_SYM_SCREEN_ON_SETUP} not found in libnative-activity.so")
    for req in (_SYM_GET_PLATFORM_MODE, _SYM_COMPONENT_HIDE):
        if req not in plt_by_name:
            raise ValueError(f"Required PLT entry {req} not found in libnative-activity.so")

    setup_va, setup_sz = sym_defs[_SYM_SCREEN_ON_SETUP]
    plat_plt = plt_by_name[_SYM_GET_PLATFORM_MODE]
    hide_plt = plt_by_name[_SYM_COMPONENT_HIDE]

    buf = bytearray(data)
    setup_fo = _v2f(setup_va)
    patched = 0

    for off in range(0, setup_sz - 16, 4):
        pc = setup_va + off
        insn = struct.unpack_from("<I", buf, setup_fo + off)[0]
        if (insn & 0xFC000000) != 0x94000000:  # BL
            continue
        imm26 = insn & 0x3FFFFFF
        if imm26 & 0x2000000:
            imm26 -= 0x4000000
        if pc + (imm26 << 2) != plat_plt:
            continue
        cmp_insn = struct.unpack_from("<I", buf, setup_fo + off + 4)[0]
        bne_insn = struct.unpack_from("<I", buf, setup_fo + off + 8)[0]
        if cmp_insn != 0x7100041F or (bne_insn & 0xFF00001F) != 0x54000001:  # CMP W0, #1; B.NE
            continue
        found_hide = False
        for delta in (12, 16, 20):
            if off + delta >= setup_sz:
                break
            hi = struct.unpack_from("<I", buf, setup_fo + off + delta)[0]
            if (hi & 0xFC000000) == 0x94000000:
                hi_imm = hi & 0x3FFFFFF
                if hi_imm & 0x2000000:
                    hi_imm -= 0x4000000
                if (pc + delta) + (hi_imm << 2) == hide_plt:
                    found_hide = True
                    break
        if not found_hide:
            continue
        buf[setup_fo + off + 8 : setup_fo + off + 12] = _ARM64_NOP
        patched += 1

    if patched != 1:
        raise ValueError(f"Expected 1 Screen::onSetup() bg guard branch, patched {patched}")

    return bytes(buf), patched


def patch_native_fast_boot(data: bytes) -> Tuple[bytes, int]:
    """Eliminate white boot flash and aggressively speed up cold startup in `libnative-activity.so`.

    Applies 8 symbol-anchored, pattern-verified ARM64 edits (across 7 groups) while preserving 100% of
    essential initialization (`Database::doInitialize`, `SystemSaveData::doLoad`,
    `SubFrameLogo::checkProductKey`, `AdManager::checkInitialized`, `MainFrame::mountResidentPackFile`,
    `SubFrameApplication` / `GameInstance` / local `savedata::Requestable`):

    1. `SubFrameLogo::onUpdate`: skip boot logo movie (state 3 -> 7 instead of 4).
    2. `BootLogoManager::onDraw`: immediately signal `+0x6d = 1` & `+0x6f = 1` and return,
       skipping the `build()` thread (6 WebP logo decodes + Vulkan uploads) and eliminating
       the `#FFFFFF` full-screen white background flash & 0.5s white fade-out wait.
    3. `Hid::loadResidentVibrateData`: stub with `RET` to skip decompressing & parsing the
       17.9 MiB Switch HD-Rumble `vib.txt` on Android (where vibration playback is a no-op).
    4. `MainFrame::onUpdate`: after resident pack mounting (state 7), jump directly to
       state 9 (`SubFrameApplication`) instead of state 8 (`SubFramePatch` online Conductor
       HTTPS check + `SubFrameAccount` cloud/external account UI init/teardown).
    5. `SpecConfig::hasPurchaseItemPack` & `PurchaseManager::getItemPackBoughtFlag`:
       return `0` from `hasPurchaseItemPack` to skip `PurchaseManager` 2.1 MiB buffer
       allocation & Google Play Billing IPC/network polling, and return `1` directly from
       `getItemPackBoughtFlag` (without dereferencing `this`) so `TitleSelect::onOpen_()`
       and `TitleSelect::update_()` never crash on a null `PurchaseManager*` while keeping
       UNLIMITED and all skins unlocked.
    6. `bxgame::views::Boot::onUpdateView`: skip loading/unloading the `"Boot"` menu
       (`boot_h.gut` + 4 `.webp` splash textures) and transition seamlessly under black fade
       into `TitleView` once `savedata::Requestable` finishes.
    7. `bxgame::views::TitleView::onUpdateView`: shorten initial title fade-in from `1.0s`
       to `0.125s` so the title screen becomes interactive ~0.875s sooner.
    """
    _v2f, sym_defs, plt_by_name = _parse_arm64_elf_symbols(data)
    for req in (
        _SYM_SUBFRAME_LOGO_UPDATE,
        _SYM_BOOT_LOGO_ON_DRAW,
        _SYM_HID_LOAD_VIBRATE,
        _SYM_MAINFRAME_ON_UPDATE,
        _SYM_SPEC_HAS_PURCHASE,
        _SYM_PURCHASE_GET_BOUGHT,
        _SYM_BOOT_UPDATE_VIEW,
        _SYM_TITLE_UPDATE_VIEW,
    ):
        if req not in sym_defs:
            raise ValueError(f"Required symbol {req} not found in libnative-activity.so")
    for req in (
        _SYM_SUBFRAME_LOGO_CHECK_KEY,
        _SYM_WAITING_MARK_DISAPPEAR,
        _SYM_MENU_LOAD,
        _SYM_VIEW_CHANGE,
        _SYM_SAVEDATA_IS_WORKING,
        _SYM_MENU_FADE_IN,
    ):
        if req not in plt_by_name:
            raise ValueError(f"Required PLT entry {req} not found in libnative-activity.so")

    def _bl_target(pc: int, insn: int) -> Optional[int]:
        if (insn & 0xFC000000) != 0x94000000:
            return None
        imm26 = insn & 0x3FFFFFF
        if imm26 & 0x2000000:
            imm26 -= 0x4000000
        return pc + (imm26 << 2)

    def _b_cond_target(pc: int, insn: int) -> Optional[int]:
        if (insn & 0xFF000010) != 0x54000000:
            return None
        imm19 = (insn >> 5) & 0x7FFFF
        if imm19 & 0x40000:
            imm19 -= 0x80000
        return pc + (imm19 << 2)

    def _encode_b(src_va: int, dst_va: int) -> int:
        delta = (dst_va - src_va) >> 2
        if not (-0x2000000 <= delta < 0x2000000):
            raise ValueError(f"ARM64 B delta out of range: {src_va:#x} -> {dst_va:#x}")
        return 0x14000000 | (delta & 0x3FFFFFF)

    buf = bytearray(data)
    patched = 0

    # 1. SubFrameLogo::onUpdate: skip logo movie (state 3 -> 7 instead of 4).
    logo_va, logo_sz = sym_defs[_SYM_SUBFRAME_LOGO_UPDATE]
    logo_fo = _v2f(logo_va)
    check_key_plt = plt_by_name[_SYM_SUBFRAME_LOGO_CHECK_KEY]
    logo_movie_patched = 0
    for off in range(0, logo_sz - 12, 4):
        pc = logo_va + off
        insn = struct.unpack_from("<I", buf, logo_fo + off)[0]
        if _bl_target(pc, insn) == check_key_plt:
            mov4 = struct.unpack_from("<I", buf, logo_fo + off + 8)[0]
            if mov4 in (0x52800088, 0x321E03E8):
                struct.pack_into("<I", buf, logo_fo + off + 8, 0x528000E8)  # MOVZ W8, #7
                logo_movie_patched += 1
    if logo_movie_patched != 1:
        raise ValueError(f"Unexpected SubFrameLogo::onUpdate layout (movie={logo_movie_patched})")
    patched += logo_movie_patched

    # 2. BootLogoManager::onDraw: immediately signal +0x6d=1 & +0x6f=1 without spawning build()
    #    or activating the white #FFFFFF boot background / 0.5s fade-out.
    blm_va, blm_sz = sym_defs[_SYM_BOOT_LOGO_ON_DRAW]
    if blm_sz < 16:
        raise ValueError(f"BootLogoManager::onDraw too small ({blm_sz} bytes)")
    blm_fo = _v2f(blm_va)
    # MOVZ W8, #1; STRB W8, [X0, #0x6d]; STRB W8, [X0, #0x6f]; RET
    struct.pack_into("<IIII", buf, blm_fo, 0x52800028, 0x3901B408, 0x3901BC08, 0xD65F03C0)
    patched += 1

    # 3. Hid::loadResidentVibrateData: skip background decompression/parsing of 17.9 MiB vib.txt.
    vib_va, vib_sz = sym_defs[_SYM_HID_LOAD_VIBRATE]
    if vib_sz < 4:
        raise ValueError(f"Hid::loadResidentVibrateData too small ({vib_sz} bytes)")
    vib_fo = _v2f(vib_va)
    buf[vib_fo : vib_fo + 4] = _ARM64_RET
    patched += 1

    # 4. MainFrame::onUpdate: state 7 exit jumps to state 9 (SubFrameApplication) instead of state 8 (SubFramePatch).
    mf_va, mf_sz = sym_defs[_SYM_MAINFRAME_ON_UPDATE]
    mf_fo = _v2f(mf_va)
    disappear_plt = plt_by_name[_SYM_WAITING_MARK_DISAPPEAR]
    disappear_offs = [
        off
        for off in range(0, mf_sz, 4)
        if _bl_target(mf_va + off, struct.unpack_from("<I", buf, mf_fo + off)[0]) == disappear_plt
    ]
    if len(disappear_offs) != 1:
        raise ValueError(f"Expected 1 WaitingMark::disappear call in MainFrame::onUpdate, found {len(disappear_offs)}")
    state8_va: Optional[int] = None
    d_off = disappear_offs[0]
    for delta in range(4, 0x40, 4):
        if d_off + delta >= mf_sz:
            break
        pc = mf_va + d_off + delta
        insn = struct.unpack_from("<I", buf, mf_fo + d_off + delta)[0]
        if (insn & 0xFF00001F) == 0x54000000:  # B.EQ
            tgt = _b_cond_target(pc, insn)
            if tgt is not None and mf_va <= tgt < mf_va + mf_sz - 8:
                t_fo = _v2f(tgt)
                w0, w1 = struct.unpack_from("<II", buf, t_fo)
                # MOV W8, #8 (ORR 0x321D03E8 or MOVZ 0x52800108); STR W8, [X19, #0x68] (0xB9006A68)
                if w0 in (0x321D03E8, 0x52800108) and w1 == 0xB9006A68:
                    state8_va = tgt
                    break
    if state8_va is None:
        raise ValueError("Could not locate MainFrame::onUpdate state 7 -> state 8 transition")
    struct.pack_into("<I", buf, _v2f(state8_va), 0x52800128)  # MOVZ W8, #9
    patched += 1

    # 5. SpecConfig::hasPurchaseItemPack -> 0 to skip Google Play Billing startup query,
    #    and PurchaseManager::getItemPackBoughtFlag -> 1 (without dereferencing `this`) so
    #    TitleSelect::onOpen_() / TitleSelect::update_() stay null-safe and keep UNLIMITED unlocked.
    pur_va, pur_sz = sym_defs[_SYM_SPEC_HAS_PURCHASE]
    if pur_sz < 8:
        raise ValueError(f"SpecConfig::hasPurchaseItemPack too small ({pur_sz} bytes)")
    pur_fo = _v2f(pur_va)
    buf[pur_fo : pur_fo + 8] = _ARM64_RET_ZERO
    patched += 1

    bought_va, bought_sz = sym_defs[_SYM_PURCHASE_GET_BOUGHT]
    if bought_sz < 8:
        raise ValueError(f"PurchaseManager::getItemPackBoughtFlag too small ({bought_sz} bytes)")
    bought_fo = _v2f(bought_va)
    buf[bought_fo : bought_fo + 8] = _ARM64_RET_ONE
    patched += 1

    # 6. bxgame::views::Boot::onUpdateView: skip loading/unloading the "Boot" menu (boot_h.gut + 4 WebP textures),
    #    still call Service::changeView("boot"), clear EnvData flag, wait for savedata::Requestable,
    #    then transition directly to TitleView (nextView = 2) under the active black fade.
    boot_va, boot_sz = sym_defs[_SYM_BOOT_UPDATE_VIEW]
    boot_fo = _v2f(boot_va)
    load_menu_plt = plt_by_name[_SYM_MENU_LOAD]
    change_view_plt = plt_by_name[_SYM_VIEW_CHANGE]
    working_plt = plt_by_name[_SYM_SAVEDATA_IS_WORKING]

    load_menu_off: Optional[int] = None
    change_view_off: Optional[int] = None
    working_offs = []
    next_view_title_va: Optional[int] = None
    for off in range(0, boot_sz, 4):
        pc = boot_va + off
        insn = struct.unpack_from("<I", buf, boot_fo + off)[0]
        tgt = _bl_target(pc, insn)
        if tgt == load_menu_plt and load_menu_off is None:
            load_menu_off = off
        elif tgt == change_view_plt and change_view_off is None:
            change_view_off = off
        elif tgt == working_plt:
            working_offs.append(off)
        elif off + 12 <= boot_sz:
            # State 13 tail: LDR X8, [X19, #8]; MOV W9, #2 (MOVZ 0x52800049 or ORR 0x321F03E9); STR W9, [X8, #0x34]
            w0, w1, w2 = struct.unpack_from("<III", buf, boot_fo + off)
            if w0 == 0xF9400668 and w1 in (0x52800049, 0x321F03E9) and w2 == 0xB9003509:
                next_view_title_va = pc

    if load_menu_off is None or change_view_off is None or len(working_offs) < 2 or next_view_title_va is None:
        raise ValueError("Could not locate Boot::onUpdateView anchors for fast boot")

    # 6a. Skip MenuManager::loadMenu("Boot", true) block: branch from `LDR X0, [X21]` (load_menu_off - 20)
    #     straight to `LDR X8, [X21]` before Service::changeView (change_view_off - 16).
    skip_load_off = load_menu_off - 20
    change_view_start_off = change_view_off - 16
    if struct.unpack_from("<I", buf, boot_fo + skip_load_off)[0] != 0xF94002A0:  # LDR X0, [X21]
        raise ValueError(f"Unexpected instruction before loadMenu at {boot_va + skip_load_off:#x}")
    if struct.unpack_from("<I", buf, boot_fo + change_view_start_off)[0] != 0xF94002A8:  # LDR X8, [X21]
        raise ValueError(f"Unexpected instruction before changeView at {boot_va + change_view_start_off:#x}")
    struct.pack_into(
        "<I", buf, boot_fo + skip_load_off, _encode_b(boot_va + skip_load_off, boot_va + change_view_start_off)
    )

    # 6b. After Service::changeView (change_view_off + 4), skip Boot->isLoaded() check:
    #     set state = 1 (so EnvData block's `state++` advances to 2) and jump to EnvData block (working_offs[0] - 44).
    after_cv_off = change_view_off + 4
    env_block_off = working_offs[0] - 44
    # Verify EnvData block starts with ADRP X8, ... and contains `AND W10, W10, #~2`
    if (struct.unpack_from("<I", buf, boot_fo + env_block_off)[0] & 0x9F00001F) != 0x90000008:
        raise ValueError(f"Unexpected EnvData block start at {boot_va + env_block_off:#x}")
    # MOVZ W8, #1; STR W8, [X19, #0x14]; B env_block_va
    struct.pack_into(
        "<III",
        buf,
        boot_fo + after_cv_off,
        0x52800028,
        0xB9001668,
        _encode_b(boot_va + after_cv_off + 8, boot_va + env_block_off),
    )

    # 6c. After 2nd isRequestWorking() + TBNZ W0, #0, ret -> branch straight to nextView = 2 (TitleView).
    patch_off = working_offs[1] + 8
    patch_va = boot_va + patch_off
    tbnz = struct.unpack_from("<I", buf, boot_fo + working_offs[1] + 4)[0]
    if (tbnz & 0xFFF8001F) != 0x37000000:  # TBNZ W0, #0, ...
        raise ValueError(f"Expected TBNZ W0, #0 after isRequestWorking() at {patch_va - 4:#x}")
    struct.pack_into("<I", buf, boot_fo + patch_off, _encode_b(patch_va, next_view_title_va))
    patched += 1

    # 7. TitleView::onUpdateView: shorten initial black fade-in from 1.0s to 0.125s.
    tv_va, tv_sz = sym_defs[_SYM_TITLE_UPDATE_VIEW]
    tv_fo = _v2f(tv_va)
    fade_in_plt = plt_by_name[_SYM_MENU_FADE_IN]
    tv_patched = 0
    for off in range(16, tv_sz, 4):
        pc = tv_va + off
        insn = struct.unpack_from("<I", buf, tv_fo + off)[0]
        if _bl_target(pc, insn) == fade_in_plt:
            # Expect `FMOV S0, #1.0` (0x1E2E1000) 4 instructions before BL MenuManager::fadeIn
            fmov_off = off - 16
            if struct.unpack_from("<I", buf, tv_fo + fmov_off)[0] == 0x1E2E1000:
                struct.pack_into("<I", buf, tv_fo + fmov_off, 0x1E281000)  # FMOV S0, #0.125
                tv_patched += 1
    if tv_patched != 1:
        raise ValueError(f"Expected 1 TitleView::onUpdateView 1.0s fadeIn site, patched {tv_patched}")
    patched += tv_patched

    return bytes(buf), patched


def patch_native_fix_pac_backtrace(data: bytes) -> Tuple[bytes, int]:
    """Disable PAC-unsafe NDK `_Unwind_Backtrace` calls in `libnative-activity.so`.

    On Android 14/15+ devices with ARM64 Pointer Authentication (PAC) enabled, the old
    statically-linked libunwind inside `libnative-activity.so` fails to strip PAC tags
    from saved `LR` values when unwinding across system/ART frames, causing an instant
    `SIGSEGV` whenever `eg::egLogging::emit_` logs any message with level >= 0x190
    (e.g. benign `TEXTURE NOT FOUND` warnings during script prefetch). Since
    `eg::egDebugging::isBacktraceEnabled()` already returns `false`, stubbing
    `egDebugging::backtrace`, `egCaptureBacktrace` (-> 0 frames), and their shared
    `_Unwind_Backtrace` target (-> `_URC_END_OF_STACK` = 5) eliminates the crash
    without affecting C++ exception unwinding (`_Unwind_RaiseException`).
    """
    _v2f, sym_defs, _plt = _parse_arm64_elf_symbols(data)
    for req in (_SYM_DEBUG_BACKTRACE, _SYM_CAPTURE_BACKTRACE):
        if req not in sym_defs:
            raise ValueError(f"Required symbol {req} not found in libnative-activity.so")

    bt_va, bt_sz = sym_defs[_SYM_DEBUG_BACKTRACE]
    cap_va, cap_sz = sym_defs[_SYM_CAPTURE_BACKTRACE]
    if bt_sz < 8 or cap_sz < 8:
        raise ValueError(f"Backtrace symbols too small (backtrace={bt_sz}, capture={cap_sz})")

    bt_fo = _v2f(bt_va)
    cap_fo = _v2f(cap_va)
    buf = bytearray(data)

    if buf[bt_fo : bt_fo + 8] == _ARM64_RET_ZERO and buf[cap_fo : cap_fo + 8] == _ARM64_RET_ZERO:
        return bytes(buf), 0

    def _find_bl_targets(va: int, fo: int, sz: int) -> list[int]:
        targets = []
        for off in range(0, sz, 4):
            insn = struct.unpack_from("<I", buf, fo + off)[0]
            if (insn & 0xFC000000) == 0x94000000:  # BL
                imm26 = insn & 0x3FFFFFF
                if imm26 & 0x2000000:
                    imm26 -= 0x4000000
                targets.append((va + off) + (imm26 << 2))
        return targets

    bt_bls = _find_bl_targets(bt_va, bt_fo, bt_sz)
    cap_bls = _find_bl_targets(cap_va, cap_fo, cap_sz)
    if len(bt_bls) != 1 or len(cap_bls) != 1 or bt_bls[0] != cap_bls[0]:
        raise ValueError(
            f"Could not uniquely anchor _Unwind_Backtrace (bt_bls={bt_bls}, cap_bls={cap_bls})"
        )
    uw_fo = _v2f(bt_bls[0])

    buf[bt_fo : bt_fo + 8] = _ARM64_RET_ZERO
    buf[cap_fo : cap_fo + 8] = _ARM64_RET_ZERO
    buf[uw_fo : uw_fo + 8] = _ARM64_RET_FIVE
    return bytes(buf), 3


def patch_native_version_string(data: bytes, version_text: str) -> Tuple[bytes, int]:
    """Override `MainFrame::getVersionString()` / `remakeVersionString()` to return `version_text`."""
    _v2f, sym_defs, _plt = _parse_arm64_elf_symbols(data)
    for req in (_SYM_MAINFRAME_GET_VERSION, _SYM_MAINFRAME_REMAKE_VERSION):
        if req not in sym_defs:
            raise ValueError(f"Required symbol {req} not found in libnative-activity.so")

    get_va, get_sz = sym_defs[_SYM_MAINFRAME_GET_VERSION]
    remake_va, remake_sz = sym_defs[_SYM_MAINFRAME_REMAKE_VERSION]
    encoded = version_text.encode("utf-8") + b"\x00"
    if get_sz < 8 or remake_sz < 8 + len(encoded):
        raise ValueError(
            f"Version string {version_text!r} ({len(encoded)} bytes) exceeds remakeVersionString capacity ({remake_sz - 8})"
        )

    str_va = remake_va + 8
    delta_get = str_va - get_va
    delta_remake = str_va - remake_va
    if not (-0x100000 <= delta_get < 0x100000):
        raise ValueError(f"ADR delta out of range: {delta_get:#x}")

    def _encode_adr_x0(delta: int) -> int:
        immlo = delta & 0x3
        immhi = (delta >> 2) & 0x7FFFF
        return 0x10000000 | (immlo << 29) | (immhi << 5)

    buf = bytearray(data)
    get_fo = _v2f(get_va)
    remake_fo = _v2f(remake_va)
    struct.pack_into("<I", buf, get_fo, _encode_adr_x0(delta_get))
    buf[get_fo + 4 : get_fo + 8] = _ARM64_RET
    struct.pack_into("<I", buf, remake_fo, _encode_adr_x0(delta_remake))
    buf[remake_fo + 4 : remake_fo + 8] = _ARM64_RET
    buf[remake_fo + 8 : remake_fo + 8 + len(encoded)] = encoded
    return bytes(buf), 2


_GUT_BG_WIDGET_RE = re.compile(
    r"(<WidgetNode>\s*<Name>bg</Name>.*?)<Children>.*?</Children>(.*?</WidgetNode>)",
    re.DOTALL,
)


def strip_gut_bg_widget(gut_bytes: bytes) -> Tuple[bytes, int]:
    """Empty `<Children>` of the `<Name>bg</Name>` widget in a `.gut` layout so it renders pure black."""
    text = gut_bytes.decode("utf-8")
    new_text, count = _GUT_BG_WIDGET_RE.subn(r"\1<Children />\2", text, count=1)
    if count != 1:
        raise ValueError("Could not locate `<WidgetNode><Name>bg</Name>...<Children>` in .gut layout")
    return new_text.encode("utf-8"), count


def patch_title_gut_layout(
    gut_bytes: bytes,
    button_rects: Dict[str, Tuple[int, Optional[int]]],
    *,
    ver_x: Optional[int] = 7,
    ver_width: Optional[int] = 600,
) -> Tuple[bytes, int]:
    """Adjust title-screen button X/Width and widen `_ver` TextNode while preserving exact XML formatting."""
    text = gut_bytes.decode("utf-8")
    edits = 0

    for btn_name, (new_x, new_w) in button_rects.items():
        pat = re.compile(
            r"(<ButtonComponentRefNodeOfComponentReferenceWidget>\s*"
            r"<IsViewEdit>[^<]*</IsViewEdit>\s*<IsLockEdit>[^<]*</IsLockEdit>\s*"
            r"<Name>" + re.escape(btn_name) + r"</Name>\s*"
            r"<Position>\s*<X>)([^<]+)(</X>\s*<Y>[^<]+</Y>\s*</Position>\s*"
            r"<Size>\s*<Width>)([^<]+)(</Width>)"
        )
        def _repl_btn(m: re.Match, nx: int = new_x, nw: Optional[int] = new_w) -> str:
            w_val = str(nw) if nw is not None else m.group(4)
            return f"{m.group(1)}{nx}{m.group(3)}{w_val}{m.group(5)}"

        text, cnt = pat.subn(_repl_btn, text)
        if cnt != 1:
            raise ValueError(f"Expected 1 ButtonComponentRefNode for {btn_name!r}, found {cnt}")
        edits += cnt

    if ver_x is not None and ver_width is not None:
        ver_pat = re.compile(
            r"(<TextNode\b[^>]*>\s*"
            r"<IsViewEdit>[^<]*</IsViewEdit>\s*<IsLockEdit>[^<]*</IsLockEdit>\s*"
            r"<Name>_ver</Name>\s*"
            r"<Position>\s*<X>)([^<]+)(</X>\s*<Y>[^<]+</Y>\s*</Position>\s*"
            r"<Size>\s*<Width>)([^<]+)(</Width>)"
        )
        text, cnt = ver_pat.subn(rf"\g<1>{ver_x}\g<3>{ver_width}\g<5>", text)
        if cnt != 1:
            raise ValueError(f"Expected 1 TextNode for '_ver', found {cnt}")
        edits += cnt

    out_bytes = text.encode("utf-8")
    ET.fromstring(out_bytes)
    return out_bytes, edits


def patch_main_gut_title_center(gut_bytes: bytes) -> Tuple[bytes, int]:
    """Align the `<Name>title</Name>` header horizontally to the center of `_save_btn` in `main_h/v.gut`."""
    text = gut_bytes.decode("utf-8")
    btn_m = re.search(
        r"<ButtonComponentRefNodeOfComponentReferenceWidget>"
        r"(?:\s*<(?:IsViewEdit|IsLockEdit)>[^<]*</(?:IsViewEdit|IsLockEdit)>)*"
        r"\s*<Name>_save_btn</Name>\s*<Position>\s*<X>([^<]+)</X>\s*<Y>[^<]+</Y>\s*</Position>\s*"
        r"<Size>\s*<Width>([^<]+)</Width>",
        text,
    )
    if btn_m is None:
        raise ValueError("Could not locate `_save_btn` ButtonComponentRefNode in main .gut layout")
    btn_center = float(btn_m.group(1)) + float(btn_m.group(2)) / 2.0

    title_pat = re.compile(
        r"(<ComponentRefNodeOfComponentReferenceWidget>"
        r"(?:\s*<(?:IsViewEdit|IsLockEdit)>[^<]*</(?:IsViewEdit|IsLockEdit)>)*"
        r"\s*<Name>title</Name>\s*<Position>\s*<X>)([^<]+)(</X>\s*<Y>[^<]+</Y>\s*</Position>\s*"
        r"<Size>\s*<Width>)([^<]+)(</Width>)"
    )

    def _repl_title(m: re.Match) -> str:
        title_w = float(m.group(4))
        new_x = int(round(btn_center - title_w / 2.0))
        return f"{m.group(1)}{new_x}{m.group(3)}{m.group(4)}{m.group(5)}"

    new_text, cnt = title_pat.subn(_repl_title, text)
    if cnt != 1:
        raise ValueError(f"Expected 1 `title` ComponentRefNode in main .gut layout, found {cnt}")

    out_bytes = new_text.encode("utf-8")
    ET.fromstring(out_bytes)
    return out_bytes, cnt


def patch_apkvision_libstub(data: bytes) -> Tuple[bytes, int]:
    """Programmatically disable ApkVision popup hooks in `lib/arm64-v8a/libstub.so`."""
    buf = bytearray(data)
    count = buf.count(b"vision")
    if count:
        buf = bytearray(bytes(buf).replace(b"vision", b"loader"))
    patched_rets = 0
    for off in _LIBSTUB_RET_OFFSETS:
        if off + 4 <= len(buf):
            buf[off : off + 4] = _ARM64_RET
            patched_rets += 1
    return bytes(buf), count + patched_rets


def patch_apkvision_dex(data: bytes) -> Tuple[bytes, int]:
    """Rename `vision` -> `loader` in `classes2.dex` and recalculate DEX SHA-1 & Adler32."""
    count = data.count(b"vision")
    if not count or not data.startswith(b"dex\n"):
        return data, 0
    buf = bytearray(data.replace(b"vision", b"loader"))
    # DEX header: 0x00..0x08 magic, 0x08..0x0c adler32(data[12:]), 0x0c..0x20 sha1(data[32:])
    sha1 = hashlib.sha1(buf[32:]).digest()
    buf[12:32] = sha1
    checksum = zlib.adler32(buf[12:]) & 0xFFFFFFFF
    struct.pack_into("<I", buf, 8, checksum)
    return bytes(buf), count


def repack_inner_zip(
    src_apk: Path,
    assetpack_entry: str,
    dst_zip: Path,
    file_replacements: Dict[str, Path],
    extra_bytes: Optional[Dict[str, bytes]] = None,
) -> None:
    """Rebuild an uncompressed inner assetpack ZIP, replacing/adding selected members."""
    from .fpd_pack import SliceFile, locate_apk_entry_data_range

    extra_bytes = extra_bytes or {}
    off, sz = locate_apk_entry_data_range(src_apk, assetpack_entry)
    dst_zip.parent.mkdir(parents=True, exist_ok=True)
    prev_limit = zipfile.ZIP64_LIMIT
    zipfile.ZIP64_LIMIT = _ZIP64_LIMIT
    written_extra: set[str] = set()
    try:
        with open(src_apk, "rb") as raw_apk:
            sf = SliceFile(raw_apk, off, sz)
            with zipfile.ZipFile(sf, "r") as zin, zipfile.ZipFile(
                dst_zip, "w", compression=zipfile.ZIP_STORED, allowZip64=True
            ) as zout:
                for info in zin.infolist():
                    out_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    out_info.compress_type = info.compress_type
                    out_info.external_attr = info.external_attr
                    if info.filename in file_replacements:
                        rep_path = file_replacements[info.filename]
                        fsize = rep_path.stat().st_size
                        with open(rep_path, "rb") as rf, zout.open(
                            out_info, "w", force_zip64=(fsize >= _ZIP64_LIMIT)
                        ) as wf:
                            shutil.copyfileobj(rf, wf, length=8 * 1024 * 1024)
                    elif info.filename in extra_bytes:
                        zout.writestr(out_info, extra_bytes[info.filename], compress_type=zipfile.ZIP_STORED)
                        written_extra.add(info.filename)
                    else:
                        with zin.open(info, "r") as rf, zout.open(
                            out_info, "w", force_zip64=(info.file_size >= _ZIP64_LIMIT)
                        ) as wf:
                            shutil.copyfileobj(rf, wf, length=8 * 1024 * 1024)
                for name, payload in extra_bytes.items():
                    if name in written_extra:
                        continue
                    out_info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                    out_info.compress_type = zipfile.ZIP_STORED
                    out_info.external_attr = 0o644 << 16
                    zout.writestr(out_info, payload, compress_type=zipfile.ZIP_STORED)
    finally:
        zipfile.ZIP64_LIMIT = prev_limit


def repack_apk(
    src_apk: Path,
    dst_apk: Path,
    file_replacements: Dict[str, Path],
    byte_replacements: Optional[Dict[str, bytes]] = None,
) -> None:
    """Stream-repack an APK, dropping old META-INF signatures and replacing selected entries."""
    byte_replacements = byte_replacements or {}
    dst_apk.parent.mkdir(parents=True, exist_ok=True)
    # Python's default zipfile.ZIP64_LIMIT is 2 GiB, but Android APKs use standard ZIP32 up to 4 GiB.
    prev_limit = zipfile.ZIP64_LIMIT
    zipfile.ZIP64_LIMIT = _ZIP64_LIMIT
    try:
        with zipfile.ZipFile(src_apk, "r") as zin, zipfile.ZipFile(
            dst_apk, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        ) as zout:
            for info in zin.infolist():
                name = info.filename
                # Strip old v1 signature files so apksigner can cleanly re-sign
                if name.startswith("META-INF/") and (
                    name.endswith((".SF", ".RSA", ".DSA", ".EC")) or name == "META-INF/MANIFEST.MF"
                ):
                    continue

                out_info = zipfile.ZipInfo(name, date_time=info.date_time)
                out_info.compress_type = info.compress_type
                out_info.external_attr = info.external_attr
                out_info.create_system = info.create_system

                if name in file_replacements:
                    rep_path = file_replacements[name]
                    fsize = rep_path.stat().st_size
                    out_info.compress_type = zipfile.ZIP_STORED
                    with open(rep_path, "rb") as rf, zout.open(
                        out_info, "w", force_zip64=(fsize >= _ZIP64_LIMIT)
                    ) as wf:
                        shutil.copyfileobj(rf, wf, length=8 * 1024 * 1024)
                elif name in byte_replacements:
                    zout.writestr(out_info, byte_replacements[name], compress_type=info.compress_type)
                else:
                    with zin.open(info, "r") as rf, zout.open(
                        out_info, "w", force_zip64=(info.file_size >= _ZIP64_LIMIT)
                    ) as wf:
                        shutil.copyfileobj(rf, wf, length=8 * 1024 * 1024)
    finally:
        zipfile.ZIP64_LIMIT = prev_limit


def find_android_build_tool(tool_name: str) -> Optional[Path]:
    """Locate `zipalign` or `apksigner` from PATH or Android SDK build-tools."""
    found = shutil.which(tool_name)
    if found:
        return Path(found)

    sdk_roots = []
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        val = os.environ.get(env)
        if val:
            sdk_roots.append(Path(val))
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        sdk_roots.append(Path(local_app) / "Android" / "Sdk")
    sdk_roots.extend([
        Path.home() / "Android" / "Sdk",
        Path.home() / "Library" / "Android" / "sdk",
    ])

    exts = (".exe", ".bat", "") if os.name == "nt" else ("",)
    for root in sdk_roots:
        bt = root / "build-tools"
        if not bt.is_dir():
            continue
        versions = sorted((d for d in bt.iterdir() if d.is_dir()), reverse=True)
        for vdir in versions:
            for ext in exts:
                cand = vdir / f"{tool_name}{ext}"
                if cand.is_file():
                    return cand
    return None


def find_keytool() -> Optional[Path]:
    """Locate `keytool` from PATH, JAVA_HOME, or standard JDK install paths."""
    found = shutil.which("keytool")
    if found:
        return Path(found)
    ext = ".exe" if os.name == "nt" else ""
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        cand = Path(java_home) / "bin" / f"keytool{ext}"
        if cand.is_file():
            return cand
    if os.name == "nt":
        for base in (Path("C:/Program Files/Java"), Path("C:/Program Files/Eclipse Adoptium")):
            if base.is_dir():
                for jdk in sorted(base.iterdir(), reverse=True):
                    cand = jdk / "bin" / "keytool.exe"
                    if cand.is_file():
                        return cand
    return None


def ensure_keystore(keystore_path: Path, alias: str = "muvluvzh", password: str = "muvluvzh") -> None:
    """Create a self-signed PKCS12 keystore via `keytool` if it does not already exist."""
    if keystore_path.is_file():
        return
    keytool = find_keytool()
    if not keytool:
        raise FileNotFoundError("`keytool` not found on PATH or standard JDK directories; provide --keystore")
    keystore_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(keytool),
        "-genkeypair",
        "-v",
        "-keystore", str(keystore_path),
        "-storetype", "PKCS12",
        "-alias", alias,
        "-keyalg", "RSA",
        "-keysize", "2048",
        "-validity", "10000",
        "-storepass", password,
        "-keypass", password,
        "-dname", "CN=MuvLuvZH, OU=LocalBuild, O=Community, L=Unknown, ST=Unknown, C=CN",
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def zipalign_apk(src_apk: Path, aligned_apk: Path) -> None:
    zipalign = find_android_build_tool("zipalign")
    if zipalign is None:
        raise FileNotFoundError("`zipalign` not found; install Android SDK build-tools or set ANDROID_HOME")
    aligned_apk.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [str(zipalign), "-p", "-f", "4", str(src_apk), str(aligned_apk)],
        check=True,
    )


def sign_and_verify_apk(
    aligned_apk: Path,
    signed_apk: Path,
    keystore_path: Path,
    alias: str = "muvluvzh",
    password: str = "muvluvzh",
) -> str:
    apksigner = find_android_build_tool("apksigner")
    if apksigner is None:
        raise FileNotFoundError("`apksigner` not found; install Android SDK build-tools or set ANDROID_HOME")
    ensure_keystore(keystore_path, alias=alias, password=password)
    signed_apk.parent.mkdir(parents=True, exist_ok=True)

    sign_cmd = [
        str(apksigner),
        "sign",
        "--ks", str(keystore_path),
        "--ks-key-alias", alias,
        "--ks-pass", f"pass:{password}",
        "--key-pass", f"pass:{password}",
        "--v1-signing-enabled", "true",
        "--v2-signing-enabled", "true",
        "--out", str(signed_apk),
        str(aligned_apk),
    ]
    subprocess.run(sign_cmd, check=True)

    verify_cmd = [str(apksigner), "verify", "--verbose", str(signed_apk)]
    res = subprocess.run(verify_cmd, check=True, capture_output=True, text=True)
    return res.stdout.strip()
