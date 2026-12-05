#!/usr/bin/env python3
"""Resource-set insertion must not enumerate the process's Objective-C classes.

Ghostty 1.4 launches on macOS 15 until the first render encoder is made, then dies inside the first
objc_getClassList call NVMTLResSet makes. The call is enough on its own: this test's Swift reproducer only defines an
availability-gated class whose metadata mentions SwiftUI.Glass (a macOS 26 type) and runs cleanly until something
enumerates every class. On macOS 15 the enumeration forces that metadata and the process aborts on the missing weak
symbol. A driver injected into every Metal process must not make a process-wide scan the application did not make.
"""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parents[1])
fails = 0


def check(name, ok, detail=''):
    global fails
    print(('ok   ' if ok else 'FAIL ') + name + (f' ({detail})' if detail else ''))
    fails += not ok


def strip_comments(s):
    s = re.sub(r'/\*.*?\*/', '', s, flags=re.S)
    return re.sub(r'//[^\n]*', '', s)


sources = sorted(p for ext in ('*.m', '*.mm', '*.c', '*.h') for p in (root / 'plugin').glob(ext))
code = '\n'.join(strip_comments(p.read_text()) for p in sources)
check('no Metal driver path enumerates the process class list',
      'objc_getClassList' not in code and 'objc_copyClassList' not in code)
# Reproduce the process-wide scan hazard when this host has a macOS 26 SDK and runs an older macOS. On macOS 26 the
# weak Glass symbol exists, so the scan is expected not to crash there; that does not weaken the source check above.
swiftc = shutil.which('swiftc')
if not swiftc:
    sys.exit('SKIP: swiftc is not installed')

SCAN_TEST = r'''
import SwiftUI
import Combine
import ObjectiveC
import Foundation

@_silgen_name("scan_system_images") func scan_system_images() -> UInt32

@available(macOS 26.0, *)
final class ScanProbeModel: NSObject {
    @Published var glass: Glass?
}

func note(_ s: String) { FileHandle.standardError.write((s + "\n").data(using: .utf8)!) }
note("ready")
if CommandLine.arguments.count > 1 {
    if CommandLine.arguments[1] == "metal-scan" {
        note("system-image scan survived \(scan_system_images())")
    } else {
        _ = objc_getClassList(nil, 0)
        note("scan survived")
    }
}
'''
arch = os.uname().machine
with tempfile.TemporaryDirectory() as d:
    src = pathlib.Path(d) / 'probe.swift'
    helper = pathlib.Path(d) / 'helper.c'
    exe = pathlib.Path(d) / 'probe'
    src.write_text(SCAN_TEST)
    helper.write_text("""
#include <objc/runtime.h>
#include <mach-o/dyld.h>
#include <stdlib.h>
#include <string.h>
static int wanted(const char *cn) {
    return !strncmp(cn, \"MTL\", 3) || !strncmp(cn, \"AGX\", 3) || !strncmp(cn, \"AMD\", 3) ||
           !strncmp(cn, \"IOAccel\", 7) || !strncmp(cn, \"CA\", 2) || !strncmp(cn, \"Apple\", 5);
}
unsigned scan_system_images(void) {
    unsigned methods = 0;
    for (uint32_t i = 0; i < _dyld_image_count(); i++) {
        const char *im = _dyld_get_image_name(i);
        if (!im || (strncmp(im, \"/System/Library/\", 16) && strncmp(im, \"/usr/lib/\", 9))) continue;
        unsigned n = 0;
        const char **names = objc_copyClassNamesForImage(im, &n);
        for (unsigned j = 0; j < n; j++) {
            if (!names[j] || !wanted(names[j])) continue;
            Class c = objc_lookUpClass(names[j]);
            unsigned mc = 0;
            Method *ms = c ? class_copyMethodList(c, &mc) : 0;
            methods += mc;
            free(ms);
        }
        free((void *)names);
    }
    return methods;
}
""")
    build = subprocess.run([swiftc, '-target', f'{arch}-apple-macosx15.0', '-O', '-o', str(exe), str(src), str(helper)],
                           capture_output=True, text=True)
    if build.returncode:
        sys.exit('SKIP: this SDK cannot build the availability-gated SwiftUI.Glass probe')
    plain = subprocess.run([str(exe)], capture_output=True, text=True)
    scan = subprocess.run([str(exe), 'scan'], capture_output=True, text=True)
    metal_scan = subprocess.run([str(exe), 'metal-scan'], capture_output=True, text=True)
    check('system-image class scan does not force application class metadata',
          metal_scan.returncode == 0, f'exit {metal_scan.returncode}')
    if plain.returncode == 0 and scan.returncode != 0:
        print(f'ok   negative control: the same process dies only when objc_getClassList runs (exit {scan.returncode})')
    elif scan.returncode == 0:
        print('note: this host survives the class scan (expected on macOS 26, where SwiftUI.Glass exists)')
    else:
        print('note: the scan probe was inconclusive on this host')

sys.exit(1 if fails else 0)
