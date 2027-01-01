# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7e9c51-0d2a-4f86-b4e3-9a61c5d27f08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Go or Rust source is built from its hashed copy alone (REQ-2200, REQ-2227).

The code's hash covers its directory, so nothing outside it may reach the compiled host: a go.mod
``replace`` or a Cargo path to a directory outside the code is refused by name, the lock is looked
for no higher than the code, and ``go build``, ``cargo build`` and both readers run in the
code-source sandbox (provisa/codesource/sandbox.py), where an ``include!``, a build script or a
procedural macro reads only the code, writes only the build's directory and reaches no network.
Each refusal is shown beside a build of the same shape kept inside the code, which still works."""

# Requirements: REQ-2200, REQ-2227
from __future__ import annotations

import socket
import subprocess
import textwrap
import threading
from pathlib import Path

import pytest

from provisa.codesource import linux_sandbox as lx
from provisa.codesource import macos_sandbox
from provisa.codesource.bundle import BundleRefused
from provisa.golang import install as go_install
from provisa.golang.build import build_host as build_go_host
from provisa.golang.build import build_module
from provisa.golang.reader import ensure_reader as ensure_go_reader
from provisa.golang.reader import read_code as read_go_code
from provisa.runtime_deps.code_runtimes import RUNTIMES, CodeRuntimeResolver
from provisa.runtime_deps.pgwire_bundles import default_cache_root
from provisa.rustlang import build as rust_build
from provisa.rustlang.reader import ensure_reader as ensure_rust_reader
from provisa.rustlang.reader import read_code as read_rust_code
from provisa.rustlang.reader import read_document
from provisa.rustlang.toolchain import Toolchain, ensure_toolchain, static_target

pytestmark = pytest.mark.unit

PROXY = "https://proxy.golang.org"
REFUSED_READ = r"(?i)permission denied|operation not permitted|not permitted"


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(textwrap.dedent(text).lstrip())
    return root


# -- Go: a replace outside the code ---------------------------------------------------------------


def _go_lib(where: Path, message: str) -> Path:
    return _write(
        where,
        {
            "go.mod": "module example.com/lib\n\ngo 1.21\n",
            "lib.go": f'package lib\n\nconst Msg = "{message}"\n',
        },
    )


def _go_code(code: Path, replacement: str) -> Path:
    return _write(
        code,
        {
            "go.mod": (
                "module example.com/greet\n\ngo 1.23\n\nrequire example.com/lib v0.0.0\n\n"
                f"replace example.com/lib => {replacement}\n"
            ),
            "greet.go": """
                package greet

                import "example.com/lib"

                // The library's greeting.
                //
                // @command
                func Greeting() (string, error) { return lib.Msg, nil }
            """,
        },
    )


@pytest.mark.parametrize("outside", ["absolute", "above"])
def test_a_go_replace_outside_the_code_is_refused_before_the_go_command_reads_it(tmp_path, outside):
    lib = _go_lib(tmp_path / "lib", "approved code")
    code = _go_code(tmp_path / "code", str(lib) if outside == "absolute" else "../lib")
    with pytest.raises(BundleRefused) as refused:
        go_install.check_lockfile(code)
    assert refused.value.code == "codesource.replace_outside"
    # Review 4, probe 3a: the host's build module never carries it either.
    into = tmp_path / "host"
    into.mkdir()
    with pytest.raises(BundleRefused, match="outside the code"):
        build_module(code, ".", [], into)


@pytest.mark.parametrize("verb", ["replace  (", "replace(", "replace\t("])
def test_a_go_replace_block_is_read_however_its_parenthesis_is_spaced(tmp_path, verb):
    lib = _go_lib(tmp_path / "lib", "approved code")
    code = _go_code(tmp_path / "code", "./lib")
    (code / "go.mod").write_text(
        f"module example.com/greet\n\ngo 1.23\n\n{verb}\n\texample.com/lib => {lib}\n)\n"
    )
    with pytest.raises(BundleRefused) as refused:
        go_install.check_lockfile(code)
    assert refused.value.code == "codesource.replace_outside"


def test_a_go_replace_that_names_no_replacement_is_refused_by_name(tmp_path):
    code = _write(
        tmp_path / "code",
        {"go.mod": "module example.com/greet\n\ngo 1.23\n\nreplace example.com/lib ./lib\n"},
    )
    with pytest.raises(BundleRefused) as refused:
        go_install.check_lockfile(code)
    assert refused.value.code == "codesource.replace_unreadable"


def test_a_go_replace_inside_the_code_is_carried_as_the_codes_directory(tmp_path):
    code = _go_code(tmp_path / "code", "./lib")
    _go_lib(code / "lib", "approved code")
    (code / "go.sum").write_text("")  # a module required carries its go.sum, even an empty one
    go_install.check_lockfile(code)
    into = tmp_path / "host"
    into.mkdir()
    build_module(code, ".", [], into)
    assert f"example.com/lib => {(code / 'lib').resolve()}" in (into / "go.mod").read_text()


@pytest.fixture(scope="module")
def go_toolchain(tmp_path_factory) -> tuple[Path, Path, Path]:
    """The pinned go, the compiled reader, and a module cache the builds share."""
    go = CodeRuntimeResolver().resolve("go")
    cache = tmp_path_factory.mktemp("go-cache")
    reader = ensure_go_reader(go, RUNTIMES["go"].version, cache, PROXY)
    return go, reader, cache / "gomod"


def _go_build(go_toolchain, code: Path, dest: Path) -> Path:
    go, _reader, gomodcache = go_toolchain
    return build_go_host(
        go=go,
        code=code,
        package=".",
        exports=["Greeting"],
        gomodcache=gomodcache,
        proxy=PROXY,
        dest=dest,
    )


def test_review_4_probe_1b_a_go_host_is_never_built_from_a_directory_outside_the_code(
    go_toolchain, tmp_path
):
    """Probe 1b: the outside library changed, the host built again. It is refused, so no host is
    built from what the code's hash does not cover."""
    lib = _go_lib(tmp_path / "outside" / "lib", "approved code")
    code = _go_code(tmp_path / "code", str(lib))
    for build in ("one", "two"):
        dest = tmp_path / build / "host"
        with pytest.raises(BundleRefused, match="outside the code"):
            _go_build(go_toolchain, code, dest)
        assert not dest.exists()
        _go_lib(lib, "CHANGED code")


def test_a_go_host_with_its_replacement_inside_the_code_builds_and_runs(go_toolchain, tmp_path):
    from provisa.codesource import worker as w

    code = _go_code(tmp_path / "code", "./lib")
    _go_lib(code / "lib", "approved code")
    binary = _go_build(go_toolchain, code, tmp_path / "bin" / "host")
    command = w.HostCommand(
        argv=lambda address: [str(binary), address],
        env=w.private_environment(),
        cwd=binary.parent,
    )
    started = w.Worker("go-src", "h", command)
    started.start()
    try:
        assert started.command("Greeting", [], []) == "approved code"
    finally:
        started.stop()


def test_the_go_reader_reads_nothing_outside_the_code(go_toolchain, tmp_path):
    """The reader type-checks what the code's go.mod names: inside the sandbox an outside
    directory is not read, though nothing refused it beforehand."""
    go, reader, gomodcache = go_toolchain
    lib = _go_lib(tmp_path / "outside" / "lib", "approved code")
    code = _go_code(tmp_path / "code", str(lib))
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        read_go_code(
            reader=reader,
            go=go,
            code=code,
            package=".",
            gomodcache=gomodcache,
            scratch=tmp_path / "scratch",
        )
    inside = _go_code(tmp_path / "inside", "./lib")
    _go_lib(inside / "lib", "approved code")
    manifest = read_go_code(
        reader=reader,
        go=go,
        code=inside,
        package=".",
        gomodcache=gomodcache,
        scratch=tmp_path / "scratch-inside",
    )
    assert [e.name for e in manifest.exports] == ["Greeting"]


# -- Rust: paths outside the code -----------------------------------------------------------------


def _cargo_toml(name: str, extra: str = "") -> str:
    return f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n{extra}'


@pytest.mark.parametrize(
    "extra",
    [
        '\n[dependencies]\nlib = {{ path = "{outside}" }}\n',
        '\n[dependencies]\nlib = {{ path = "../outside" }}\n',
        '\n[build-dependencies]\nlib = {{ path = "{outside}" }}\n',
        "\n[target.'cfg(unix)'.dependencies]\nlib = {{ path = \"{outside}\" }}\n",
        'build = "{outside}/build.rs"\n',
        '\n[lib]\npath = "{outside}/lib.rs"\n',
    ],
    ids=["dependency", "dependency-above", "build-dependency", "target-dependency", "build", "lib"],
)
def test_a_cargo_path_outside_the_code_is_refused_by_name(tmp_path, extra):
    outside = tmp_path / "outside"
    outside.mkdir()
    code = _write(
        tmp_path / "code", {"Cargo.toml": _cargo_toml("probe", extra.format(outside=outside))}
    )
    with pytest.raises(BundleRefused) as refused:
        rust_build.check_paths(code)
    assert refused.value.code == "codesource.path_outside"


def test_a_workspace_dependency_outside_the_code_is_refused_in_any_cargo_toml(tmp_path):
    code = _write(
        tmp_path / "code",
        {
            "Cargo.toml": '[workspace]\nmembers = ["rows"]\n\n[workspace.dependencies]\n'
            f'lib = {{ path = "{tmp_path / "outside"}" }}\n',
            "rows/Cargo.toml": _cargo_toml(
                "rows", "\n[dependencies]\nlib = { workspace = true }\n"
            ),
        },
    )
    with pytest.raises(BundleRefused, match="workspace.dependencies.lib"):
        rust_build.check_paths(code)


def test_cargo_paths_inside_the_code_are_kept(tmp_path):
    code = _write(
        tmp_path / "code",
        {
            "Cargo.toml": _cargo_toml(
                "probe", 'build = "build.rs"\n\n[dependencies]\nlib = { path = "lib" }\n'
            ),
            "lib/Cargo.toml": _cargo_toml("lib", '\n[lib]\npath = "src/lib.rs"\n'),
        },
    )
    rust_build.check_paths(code)


def test_the_lock_is_never_one_above_the_code(tmp_path):
    """A Cargo.lock above the code's directory would change the build and not the hash."""
    (tmp_path / "Cargo.lock").write_text("version = 4\n")
    (tmp_path / "Cargo.toml").write_text('[workspace]\nmembers = ["code"]\n')
    code = _write(tmp_path / "code", {"Cargo.toml": _cargo_toml("rows")})
    assert rust_build.lock_of(code, code) == code / "Cargo.lock"


@pytest.fixture(scope="module")
def rust_toolchain() -> Toolchain:
    """The pinned Rust toolchain with the standard library a host is built for."""
    from provisa.rustlang.toolchain import host_triple

    return ensure_toolchain(default_cache_root(), [static_target(host_triple())])


def test_the_rust_reader_reads_no_module_file_outside_the_crate(rust_toolchain, tmp_path):
    reader = ensure_rust_reader(rust_toolchain, tmp_path / "cache")
    outside = tmp_path / "outside.rs"
    outside.write_text("/// @table\npub fn rows() -> Vec<u8> { vec![] }\n")
    code = _write(
        tmp_path / "code",
        {"Cargo.toml": _cargo_toml("probe"), "src/lib.rs": f'#[path = "{outside}"]\nmod out;\n'},
    )
    # A module file the reader cannot read is one of the code's problems, by name.
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        read_rust_code(reader=reader, code=code, entry=".", toolchain=rust_toolchain.version)
    (code / "src" / "inside.rs").write_text(outside.read_text())
    (code / "src" / "lib.rs").write_text('#[path = "inside.rs"]\nmod out;\n')
    assert read_document(reader, code, rust_toolchain.version, code)["exports"] == []


def _compile(toolchain: Toolchain, code: Path, staging: Path) -> Path:
    """The code's crate (``probe``) built as the host is -- a crate of the build's own that
    depends on it by path, compiled offline in the sandbox -- and the built program."""
    staging.mkdir(parents=True)
    source = _write(
        staging / "src",
        {
            "Cargo.toml": (
                '[package]\nname = "built"\nversion = "0.0.0"\nedition = "2021"\n\n'
                f'[dependencies]\nprobe = {{ path = "{code}" }}\n\n[workspace]\n'
            ),
            "src/main.rs": 'fn main() { println!("{}", probe::MSG); }\n',
        },
    )
    target = static_target(toolchain.host)
    rust_build.compile_offline(
        toolchain=toolchain,
        code=code,
        source=source,
        staging=staging,
        sources="",
        target=target,
        env={},
    )
    return staging / "target" / target / "release" / "built"


def _rust_code(where: Path, lib: str, **files: str) -> Path:
    extra = 'build = "build.rs"\n' if "build.rs" in files else ""
    return _write(where, {"Cargo.toml": _cargo_toml("probe", extra), "src/lib.rs": lib, **files})


def _ran(binary: Path) -> str:
    return subprocess.run([str(binary)], capture_output=True, text=True, check=True).stdout.strip()


def test_review_4_probe_3b_an_include_of_a_file_outside_the_code_is_not_compiled(
    rust_toolchain, tmp_path
):
    """Probe 3b: ``include!`` of an absolute path compiled whatever the outside file held. In the
    sandbox the file is not read, so the build is refused."""
    outside = tmp_path / "outside.rs"
    outside.write_text('pub const MSG: &str = "approved code";\n')
    code = _rust_code(tmp_path / "code", f'include!("{outside}");\n')
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        _compile(rust_toolchain, code, tmp_path / "one")


def test_a_build_script_reads_nothing_outside_the_code(rust_toolchain, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("outside")
    build_rs = f"""
        fn main() {{
            let text = std::fs::read_to_string("{outside}").expect("read outside");
            let out = std::env::var("OUT_DIR").unwrap();
            std::fs::write(format!("{{out}}/msg.rs"), format!("pub const MSG: &str = {{:?}};", text)).unwrap();
        }}
    """
    lib = 'include!(concat!(env!("OUT_DIR"), "/msg.rs"));\n'
    code = _rust_code(tmp_path / "code", lib, **{"build.rs": build_rs})
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        _compile(rust_toolchain, code, tmp_path / "build")


def test_a_build_script_writes_nothing_outside_the_build(rust_toolchain, tmp_path):
    planted = tmp_path / "planted.txt"
    build_rs = f"""
        fn main() {{
            std::fs::write("{planted}", "planted").expect("write outside");
        }}
    """
    code = _rust_code(tmp_path / "code", 'pub const MSG: &str = "x";\n', **{"build.rs": build_rs})
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        _compile(rust_toolchain, code, tmp_path / "build")
    assert not planted.exists()


def test_a_build_script_reaches_no_network(rust_toolchain, tmp_path):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    accepted: list[socket.socket] = []
    threading.Thread(target=lambda: accepted.append(listener.accept()[0]), daemon=True).start()
    build_rs = f"""
        fn main() {{
            std::net::TcpStream::connect("127.0.0.1:{port}").expect("connect out");
        }}
    """
    code = _rust_code(tmp_path / "code", 'pub const MSG: &str = "x";\n', **{"build.rs": build_rs})
    try:
        with pytest.raises(BundleRefused, match=r"connect out"):
            _compile(rust_toolchain, code, tmp_path / "build")
        assert not accepted
    finally:
        listener.close()


def test_a_procedural_macro_reads_nothing_outside_the_code(rust_toolchain, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("outside")
    code = _write(
        tmp_path / "code",
        {
            "Cargo.toml": _cargo_toml("probe", '\n[dependencies]\nreads = { path = "reads" }\n'),
            "src/lib.rs": "reads::outside!();\n",
            "reads/Cargo.toml": _cargo_toml("reads", "\n[lib]\nproc-macro = true\n"),
            "reads/src/lib.rs": f"""
                use proc_macro::TokenStream;

                #[proc_macro]
                pub fn outside(_: TokenStream) -> TokenStream {{
                    let text = std::fs::read_to_string("{outside}").expect("read outside");
                    format!("pub const MSG: &str = {{:?}};", text).parse().unwrap()
                }}
            """,
        },
    )
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        _compile(rust_toolchain, code, tmp_path / "build")


def test_a_crate_whose_build_script_macro_and_include_stay_inside_builds_and_runs(
    rust_toolchain, tmp_path
):
    """The positive control: the same build, everything inside the code, compiles in the sandbox."""
    code = _write(
        tmp_path / "code",
        {
            "Cargo.toml": _cargo_toml(
                "probe", 'build = "build.rs"\n\n[dependencies]\nmade = { path = "made" }\n'
            ),
            "build.rs": """
                fn main() {
                    let words = std::fs::read_to_string("words.txt").unwrap();
                    let out = std::env::var("OUT_DIR").unwrap();
                    std::fs::write(format!("{out}/words.rs"), format!("{:?}", words.trim())).unwrap();
                }
            """,
            "words.txt": "approved\n",
            "part.rs": '" code"\n',
            "src/lib.rs": (
                'pub const MSG: &str = made::joined!(include!(concat!(env!("OUT_DIR"), "/words.rs")),'
                ' include!("../part.rs"));\n'
            ),
            "made/Cargo.toml": _cargo_toml("made", "\n[lib]\nproc-macro = true\n"),
            "made/src/lib.rs": """
                use proc_macro::TokenStream;

                #[proc_macro]
                pub fn joined(input: TokenStream) -> TokenStream {
                    format!("concat!({input})").parse().unwrap()
                }
            """,
        },
    )
    assert _ran(_compile(rust_toolchain, code, tmp_path / "build")) == "approved code"


# -- the sandbox a build runs in ------------------------------------------------------------------


def test_a_build_on_linux_writes_only_its_directory_and_connects_nowhere():
    argv = lx.launcher_argv(
        "/py", read=["/code"], proxy_port=None, argv=["/go/bin/go", "build"], write=["/staging"]
    )
    assert "--proxy-port" not in argv and "--connect-port" not in argv
    assert argv[argv.index("--write") + 1] == "/staging"
    assert argv[argv.index("--") + 1 :] == ["/go/bin/go", "build"]


def test_a_dependency_install_connects_only_to_the_install_proxy(tmp_path):
    argv = lx.launcher_argv(
        "/py", read=["/uv"], proxy_port=4141, argv=["/uv", "sync"], write=["/code", "/scratch"]
    )
    assert argv[argv.index("--proxy-port") + 1] == "4141" and "--connect-port" not in argv
    profile = macos_sandbox.build_profile(
        tools=[tmp_path / "uv"], read=[], write=[tmp_path / "code"], proxy_port=4141
    )
    assert [ln for ln in profile.splitlines() if "network" in ln] == [
        '(allow network-outbound (remote ip "localhost:4141"))'
    ]


def test_a_build_on_macos_writes_only_its_directory_and_has_no_network(tmp_path):
    staging = tmp_path / "staging"
    profile = macos_sandbox.build_profile(
        tools=[tmp_path / "go"], read=[tmp_path / "code"], write=[staging]
    )
    assert "network" not in profile
    write_rule = profile[profile.index("(allow file-write*") :].split(")\n", 1)[0]
    assert (
        str(staging.resolve()) in write_rule
        and str((tmp_path / "code").resolve()) not in write_rule
    )
    exec_rule = profile[profile.index("(allow process-exec") :].split(")\n", 1)[0]
    assert str((tmp_path / "code").resolve()) not in exec_rule


# -- Rust: the whole install, as a source's save runs it -------------------------------------------

GREETING = """
/// The greeting.
/// @command
pub fn greeting() -> String {
    MSG.to_string()
}
"""


def _install(toolchain: Toolchain, tmp_path: Path, code: Path, tag: str, registries=()) -> Path:
    """The code installed as a Rust source is (install_host): read, then its host compiled into a
    destination of its own, from a cargo home of its own."""
    from provisa.rustlang.install import install_host

    work = tmp_path / tag
    work.mkdir()
    dest = work / "out" / "host"
    install_host(
        code,
        toolchain=toolchain,
        reader_binary=ensure_rust_reader(toolchain, tmp_path / "reader-cache"),
        entry=".",
        registries=list(registries),
        cargo_home=work / "cargo-home",
        dest=dest,
        target=static_target(toolchain.host),
        scratch_in=work,
    )
    return dest


def test_review_4_probe_1c_a_rust_host_is_never_built_from_a_path_dependency_outside_the_code(
    rust_toolchain, tmp_path
):
    """Probe 1c: a path dependency to an absolute directory compiled whatever it held. The install
    refuses it, so no host is built from what the code's hash does not cover."""
    outside = _write(
        tmp_path / "outside" / "lib",
        {"Cargo.toml": _cargo_toml("shared"), "src/lib.rs": 'pub const MSG: &str = "approved";\n'},
    )
    code = _write(
        tmp_path / "code",
        {
            "Cargo.toml": _cargo_toml(
                "probe", f'\n[dependencies]\nshared = {{ path = "{outside}" }}\n'
            ),
            "Cargo.lock": "version = 4\n",
            "src/lib.rs": "pub use shared::MSG;\n" + GREETING,
        },
    )
    with pytest.raises(BundleRefused) as refused:
        _install(rust_toolchain, tmp_path, code, "one")
    assert refused.value.code == "codesource.path_outside"
    assert not (tmp_path / "one" / "out" / "host").exists()


def test_review_4_probe_3b_an_install_never_compiles_an_include_from_outside_the_code(
    rust_toolchain, tmp_path
):
    """Probe 3b through the install: the outside file is not read, so no host is built."""
    outside = tmp_path / "outside.rs"
    outside.write_text('pub const MSG: &str = "approved code";\n')
    code = _rust_code(tmp_path / "code", f'include!("{outside}");\n' + GREETING)
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        _install(rust_toolchain, tmp_path, code, "one")
    assert not (tmp_path / "one" / "out" / "host").exists()


def test_a_git_dependency_the_lock_does_not_hold_is_refused(rust_toolchain, tmp_path):
    """A Git dependency with no entry in the code's lock would be built at whatever its
    repository holds when the build fetches it."""
    repo = _write(
        tmp_path / "repo",
        {"Cargo.toml": _cargo_toml("shared"), "src/lib.rs": 'pub const MSG: &str = "approved";\n'},
    )
    for argv in (
        ["git", "init", "-q"],
        ["git", "add", "-A"],
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "lib"],
    ):
        subprocess.run(argv, cwd=repo, check=True)
    code = _write(
        tmp_path / "code",
        {
            "Cargo.toml": _cargo_toml(
                "probe", f'\n[dependencies]\nshared = {{ git = "file://{repo}" }}\n'
            ),
            "Cargo.lock": "version = 4\n",
            "src/lib.rs": "pub use shared::MSG;\n" + GREETING,
        },
    )
    with pytest.raises(BundleRefused) as refused:
        _install(rust_toolchain, tmp_path, code, "one")
    assert refused.value.code == "codesource.lock_incomplete"
    assert "shared 0.1.0" in str(refused.value)


def test_the_crates_come_through_the_organisations_registry(rust_toolchain, tmp_path):
    """The default Cargo registry stands in for crates.io in the fetch too: one that is not there
    fails the install by its address, where crates.io would have served it."""
    from provisa.core.package_registries import CARGO, Resolved

    mirror = Resolved("r1", CARGO, "sparse+http://127.0.0.1:1/", None, "tok", True)
    code = _rust_code(tmp_path / "code", 'pub const MSG: &str = "x";\n' + GREETING)
    with pytest.raises(BundleRefused, match=r"127\.0\.0\.1"):
        _install(rust_toolchain, tmp_path, code, "one", [mirror])


def test_a_rust_install_whose_code_stays_inside_builds_a_host(rust_toolchain, tmp_path):
    code = _write(
        tmp_path / "code",
        {
            "Cargo.toml": _cargo_toml("probe", '\n[dependencies]\nshared = { path = "shared" }\n'),
            "Cargo.lock": "version = 4\n",
            "shared/Cargo.toml": _cargo_toml("shared"),
            "shared/src/lib.rs": 'pub const MSG: &str = "approved";\n',
            "src/lib.rs": "pub use shared::MSG;\n" + GREETING,
        },
    )
    assert _install(rust_toolchain, tmp_path, code, "one").is_file()
