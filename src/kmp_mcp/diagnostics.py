"""Error parsers: one small function per toolchain, all returning {file, line, message}."""
import re

MAX_ERRORS = 20
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _error(message: str, file: str | None = None, line: str | int | None = None) -> dict:
    return {"file": file, "line": int(line) if line else None, "message": message.strip()[:500]}


def gradle(text: str) -> list[dict]:
    found = [_error(m["msg"], m["file"], m["line"]) for m in
             re.finditer(r"^e: (?:file://)?(?P<file>/[^:\n]+):(?P<line>\d+):\d+:? (?P<msg>.*)$", text, re.M)]
    found += [_error(m["msg"]) for m in re.finditer(r"^e: (?!file:|/)(?P<msg>.*)$", text, re.M)]
    found += xcode_style(text, r"java|xml")
    if found:
        return found
    # no source error (dependency, daemon, configuration...): the "What went wrong" block says why
    return [_error(" ".join(part.strip() for part in block.splitlines()))
            for block in re.findall(r"^\* What went wrong:\n(.*?)(?:\n\n|\n\* |\Z)", text, re.M | re.S)]


def maven(text: str) -> list[dict]:
    found = [_error(m["msg"], m["file"], m["line"]) for m in
             re.finditer(r"^\[ERROR\] (?P<file>/[^:\n]+\.java):\[(?P<line>\d+),\d+\] (?P<msg>.*)$", text, re.M)]
    for artifact in re.findall(r"artifact (\S+) has not been downloaded", text):
        found.append(_error(f"dependency {artifact} is not in the local Maven repository and Maven runs offline (-o). "
                            "Only propagate() downloads dependencies: put this in NOT_DONE."))
    if found:
        return found
    return [_error(m) for m in re.findall(r"^\[ERROR\] (Failed to execute goal.*)$", text, re.M)]


def xcode_style(text: str, extensions: str) -> list[dict]:
    pattern = rf"^(?P<file>/[^:\n]+\.(?:{extensions})):(?P<line>\d+):(?:\d+:)? (?:fatal )?error: (?P<msg>.*)$"
    return [_error(m["msg"], m["file"], m["line"]) for m in re.finditer(pattern, text, re.M)]


def xcode(text: str) -> list[dict]:
    found = xcode_style(text, "swift|h|m|plist|xcodeproj")
    return found or [_error(m) for m in re.findall(r"^(?:xcodebuild: )?error: (.*)$", text, re.M)]


def npm(text: str) -> list[dict]:
    found = [_error(m["msg"], m["file"], m["line"]) for m in
             re.finditer(r"^(?P<file>[^\s:][^:\n]*):(?P<line>\d+):\d+: ERROR: (?P<msg>.*)$", text, re.M)]
    if not found:
        for message in re.findall(r"^error during build:\n(.+)$", text, re.M):
            source = re.search(r'from "([^"]+)"', message)
            found.append(_error(message, source[1] if source else None))
    return found + [_error(m) for m in re.findall(r"^npm (?:ERR!|error) (\S.*)$", text, re.M)]


def smoke(text: str) -> list[dict]:
    return [_error(m) for m in re.findall(r"^(SMOKE FAIL .*|(?:desktop|web)-smoke: .*)$", text, re.M)]


def propagate(text: str) -> list[dict]:
    """propagate.sh's own checks; its Gradle part is covered by gradle()."""
    lines = re.findall(r"^(cannot .*|shared build failed|missing /.*|JS dependency mismatch.*|  \S+: (?:missing in|web has) .*)$",
                       text, re.M)
    return [_error(m) for m in lines]


PARSERS = {"gradle": gradle, "maven": maven, "xcode": xcode, "npm": npm, "smoke": smoke, "propagate": propagate}


def parse(text: str, toolchains) -> list[dict]:
    """Errors of the given toolchains found in a build log, without duplicates, at most MAX_ERRORS."""
    text = ANSI.sub("", text)
    unique = {}
    for toolchain in toolchains:
        for error in PARSERS[toolchain](text):
            unique.setdefault(tuple(error.values()), error)
    return list(unique.values())[:MAX_ERRORS]
