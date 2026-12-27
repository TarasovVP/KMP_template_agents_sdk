import os

import pytest

from kmp_mcp import reading
from kmp_mcp.core import Denied

HEADER = '''@protocol SharedPlatformHelper;
__attribute__((swift_name("KotlinBase")))
@interface SharedBase : NSObject
+ (void)initialize __attribute__((objc_requires_super));
@end

@interface SharedBase (SharedBaseCopying) <NSCopying>
@end

__attribute__((swift_name("PlatformHelper")))
@protocol SharedPlatformHelper
@required
@property (readonly) NSString *platformIdentifier __attribute__((swift_name("platformIdentifier")));
@end

__attribute__((objc_subclassing_restricted))
__attribute__((swift_name("SystemInfo")))
@interface SharedSystemInfo : SharedBase
- (instancetype)init __attribute__((swift_name("init()"))) __attribute__((objc_designated_initializer));
+ (instancetype)new __attribute__((availability(swift, unavailable, message="use object initializers instead")));
- (NSString *)getInfo __attribute__((swift_name("getInfo()")));
@end
'''

DTS = '''type Nullable<T> = T | null | undefined
declare function KtSingleton<T>(): T & (abstract new() => any);
export declare function getInfo(): string;
export declare class Info {
    constructor(name: string);
    get name(): string;
}
'''


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_search(tmp_path):
    write(tmp_path / "a" / "one.kt", "fun getInfo() = 1\n")
    write(tmp_path / "a" / "build" / "gen.kt", "fun getInfo() = 2\n")
    result = reading.search(tmp_path, r"get\w+\(", ".")
    assert result == {"matches": [{"file": "a/one.kt", "line": 1, "text": "fun getInfo() = 1"}], "truncated": False}
    assert reading.search(tmp_path, "getInfo", "a/build")["matches"][0]["file"] == "a/build/gen.kt"
    assert reading.search(tmp_path, "getInfo", "a/one.kt")["matches"]


def test_search_is_capped(tmp_path):
    write(tmp_path / "f", "x\n" * 500)
    result = reading.search(tmp_path, "x", ".")
    assert len(result["matches"]) == 100 and result["truncated"]


@pytest.mark.parametrize("path", ["..", "/etc", "a/../..", "out"])
def test_reading_stays_inside_the_root(tmp_path, path):
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    os.symlink("/etc", root / "out")
    for call in (lambda: reading.search(root, "x", path), lambda: reading.list_files(root, path)):
        with pytest.raises(Denied):
            call()


def test_search_does_not_follow_a_file_link_out(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    write(tmp_path / "secret", "token\n")
    os.symlink(tmp_path / "secret", root / "link")
    assert reading.search(root, "token", ".")["matches"] == []


def test_bad_regex(tmp_path):
    with pytest.raises(ValueError, match="regex"):
        reading.search(tmp_path, "(", ".")


def test_list_files(tmp_path):
    write(tmp_path / "a" / "x.swift", "")
    write(tmp_path / "a" / "y.kt", "")
    write(tmp_path / "node_modules" / "z.swift", "")
    assert reading.list_files(tmp_path, ".", "*.swift") == {"files": ["a/x.swift"], "truncated": False}
    assert reading.list_files(tmp_path, "a")["files"] == ["a/x.swift", "a/y.kt"]
    assert reading.list_files(tmp_path, ".", "a/*.kt")["files"] == ["a/y.kt"]


def test_contract(tmp_path):
    assert reading.contract(tmp_path) == {"exists": False}
    write(tmp_path / "logs" / "contract.txt",
          "generated: 2026-01-01 10:00:00\nshared HEAD: abc (dirty)\nshared rev: f00\nshared.h ios-arm64: aaa\nx.d.ts: bbb\n")
    assert reading.contract(tmp_path) == {
        "exists": True, "generated": "2026-01-01 10:00:00", "shared_head": "abc (dirty)", "shared_rev": "f00",
        "hashes": {"shared.h ios-arm64": "aaa", "x.d.ts": "bbb"}}


def test_swift_api(tmp_path):
    write(tmp_path / reading.HEADERS["consumed"], HEADER)
    result = reading.exported_api(tmp_path, "swift")
    assert result["source"] == reading.HEADERS["consumed"]
    assert [(s["name"], s["kind"]) for s in result["symbols"]] == [("PlatformHelper", "protocol"), ("SystemInfo", "class")]
    assert [m["name"] for m in result["symbols"][1]["members"]] == ["init()", "getInfo()"]
    assert result["symbols"][1]["members"][1]["declaration"] == "- (NSString *)getInfo"


def test_js_api(tmp_path):
    write(tmp_path / reading.DTS_DIRS["built"] / "pkg.d.ts", DTS)
    result = reading.exported_api(tmp_path, "js", "built")
    assert [(s["name"], s["kind"]) for s in result["symbols"]] == [("getInfo", "function"), ("Info", "class")]
    assert [m["name"] for m in result["symbols"][1]["members"]] == ["constructor", "name"]


def test_api_without_artifacts(tmp_path):
    with pytest.raises(ValueError, match="propagate"):
        reading.exported_api(tmp_path, "swift")
    with pytest.raises(ValueError, match="build_shared"):
        reading.exported_api(tmp_path, "js", "built")
