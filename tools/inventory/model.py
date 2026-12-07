"""Schema and domain types for `.chezmoidata/*.toml`.

A package declares where it installs (`on`, optional `env`), how it installs (`via` plus
its backend block), zsh `completions` and `lazy_completions`, and per-target `overrides` (each replacing the
backend block or switching `via`). `via = "system"` resolves through `Platform.system`.

Agent skills taken unchanged from a GitHub repository are declared in one of two places: a
package's `skills`, which go wherever the package goes, or a `skills.toml` group, which says
where itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self, assert_never, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    PlainSerializer,
    StringConstraints,
    Tag,
    WithJsonSchema,
    model_validator,
)

Os = Literal["darwin", "linux"]
Arch = Literal["arm64", "amd64"]
Env = Literal["native", "orbstack"]
OS_ENVS: dict[Os, tuple[Env, ...]] = {
    "darwin": ("native",),
    "linux": ("native", "orbstack"),
}
SystemBackend = Literal["brew", "dnf"]
Backend = Literal["brew", "dnf", "mise", "uv", "upstream"]
Via = Literal["system", "mise", "uv", "upstream"]
BACKENDS: tuple[Backend, ...] = get_args(Backend)
VIAS: tuple[Via, ...] = get_args(Via)

NonEmpty = Annotated[str, StringConstraints(min_length=1)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- machines: who ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Target:
    """Concrete runtime coordinates a selector or override matches against."""

    os: Os
    arch: Arch
    env: Env


class Platform(Strict):
    """A kind of machine: its OS and the package manager that comes with it."""

    os: Os
    system: SystemBackend


class Machine(Strict):
    """One render target. Keyed `<os>-<arch>` for native, `<os>-<arch>-<env>` otherwise."""

    platform: NonEmpty
    arch: Arch
    env: Env = "native"


class OsSel(Strict):
    os: Os

    @property
    def tag(self) -> str:
        return self.os

    def matches(self, t: Target) -> bool:
        return self.os == t.os

    def targets(self) -> list[Target]:
        return [Target(os=self.os, arch=a, env=e) for a in get_args(Arch) for e in OS_ENVS[self.os]]


class OsArchSel(Strict):
    os: Os
    arch: Arch

    @property
    def tag(self) -> str:
        return f"{self.os}/{self.arch}"

    def matches(self, t: Target) -> bool:
        return self.os == t.os and self.arch == t.arch

    def targets(self) -> list[Target]:
        return [Target(os=self.os, arch=self.arch, env=e) for e in OS_ENVS[self.os]]


Selector = OsSel | OsArchSel


def parse_selector(v: Any) -> Selector:
    """`darwin` | `darwin/amd64` (or an already-parsed selector) -> the selector."""
    match v:
        case OsSel() | OsArchSel():
            return v
        case str():
            os_, sep, arch = v.partition("/")
            if os_ not in get_args(Os) or (sep and arch not in get_args(Arch)):
                raise ValueError(f"unknown tag {v!r}")
            return (
                OsArchSel.model_validate({"os": os_, "arch": arch})
                if sep
                else OsSel.model_validate({"os": os_})
            )
        case _:
            raise ValueError("tags are strings: darwin, linux, or os/arch")


TAGS = [*get_args(Os), *(f"{o}/{a}" for o in get_args(Os) for a in get_args(Arch))]

# Round-trips as its tag, so a dumped package re-parses and error paths read like the file;
# to JSON Schema it is the tag too (an enum), not the parsed object.
SelectorField = Annotated[
    Selector,
    BeforeValidator(parse_selector),
    PlainSerializer(lambda s: s.tag, return_type=str),
    WithJsonSchema(
        {"type": "string", "enum": TAGS, "description": "a machine tag: an OS, or os/arch"}
    ),
]


def parse_envs(v: Any) -> tuple[Env, ...]:
    """`"native"` | `["native", "orbstack"]` (or an already-parsed tuple) -> tuple of envs."""
    valid = get_args(Env)
    match v:
        case tuple() if v and all(x in valid for x in v):
            return v
        case str():
            if v not in valid:
                raise ValueError(f"unknown env {v!r}")
            return (v,)
        case list():
            if not v:
                raise ValueError("env list cannot be empty")
            for x in v:
                if not isinstance(x, str) or x not in valid:
                    raise ValueError(f"unknown env {x!r}")
            return tuple(dict.fromkeys(v))
        case _:
            raise ValueError("env must be 'native', 'orbstack', or a non-empty list of them")


EnvField = Annotated[
    tuple[Env, ...],
    BeforeValidator(parse_envs),
    PlainSerializer(lambda es: list(es), return_type=list[str]),
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "string", "enum": list(get_args(Env))},
                {
                    "type": "array",
                    "items": {"type": "string", "enum": list(get_args(Env))},
                    "minItems": 1,
                },
            ],
            "description": "runtime environment(s): native, orbstack, or a non-empty list",
        }
    ),
]


class _Placed(Strict):
    """Declared for some machines: `on` tags, narrowed by `env`."""

    on: Annotated[list[SelectorField], Field(min_length=1)]
    env: EnvField | None = None  # omitted means every env; string or non-empty list

    @model_validator(mode="after")
    def _env_reaches_on(self) -> Self:
        if self.env is not None:
            allowed = set(self.env)
            if dead := [s.tag for s in self.on if not (allowed & set(OS_ENVS[s.os]))]:
                raise ValueError(f"env {list(self.env)!r} never matches {dead}")
        return self

    def matches(self, t: Target) -> bool:
        return any(s.matches(t) for s in self.on) and (self.env is None or t.env in self.env)


# --- skills: agent skills taken unchanged from upstream ----------------------------------------


def _skill_dir(v: str) -> str:
    if any(part in ("", ".", "..") for part in v.split("/")):
        raise ValueError("a directory inside the repository, like skills/name")
    return v


GithubRepo = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")]
SkillDir = Annotated[
    NonEmpty,
    AfterValidator(_skill_dir),
    WithJsonSchema({"type": "string", "pattern": r"^[^/]+(/[^/]+)*$"}),
]


class SkillSource(Strict):
    """Skills of one GitHub repository, installed as upstream wrote them. A skill we change
    is a fork (tools/vendor/); one an application writes itself is the application's."""

    repo: GithubRepo  # owner/repo
    ref: NonEmpty | None = None  # branch, tag or commit; absent follows the default branch
    # each a directory holding a SKILL.md; the skill is named after the directory
    paths: Annotated[list[SkillDir], Field(min_length=1)]

    @model_validator(mode="after")
    def _one_skill_per_name(self) -> Self:
        names = [skill_name(p) for p in self.paths]
        if dup := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"paths name the skill {dup[0]!r} more than once")
        return self


def skill_name(path: str) -> str:
    return path.rsplit("/", 1)[-1]


class SkillGroup(_Placed, SkillSource):
    """A `skills.toml` entry: a source that belongs to no package, so it says where it goes."""


# --- install: how -------------------------------------------------------------------------------


# Every block's `name` is the package's name on that backend when it differs from the
# key; absent means the key. A block with nothing set is the plain install and the
# default (`git: { on: [...] }` is a Formula() on macos, an Rpm() on fedora).


class Formula(Strict):
    name: NonEmpty | None = None


class Cask(Strict):
    cask: NonEmpty


def _brew_tag(v: Any) -> str | None:
    match v:
        case {"cask": _, "name": _}:
            return None
        case Cask() | {"cask": _}:
            return "cask"
        case _:
            return "formula"


Brew = Annotated[
    Annotated[Formula, Tag("formula")] | Annotated[Cask, Tag("cask")],
    Discriminator(
        _brew_tag,
        custom_error_type="brew_variant",
        custom_error_message="a formula ({ name }) or a cask ({ cask }), not both",
    ),
]


class Rpm(Strict):
    """From Fedora's standard repos."""

    name: NonEmpty | None = None


class CoprRpm(Strict):
    """From a COPR repo (owner/project), enabled first."""

    name: NonEmpty | None = None
    copr: NonEmpty


class RepofileRpm(Strict):
    """From a third-party repo whose .repo file (URL) is added first."""

    name: NonEmpty | None = None
    repofile: NonEmpty


def _dnf_tag(v: Any) -> str | None:
    match v:
        case {"copr": _, "repofile": _}:
            return None
        case CoprRpm() | {"copr": _}:
            return "copr"
        case RepofileRpm() | {"repofile": _}:
            return "repofile"
        case _:
            return "rpm"


Dnf = Annotated[
    Annotated[Rpm, Tag("rpm")]
    | Annotated[CoprRpm, Tag("copr")]
    | Annotated[RepofileRpm, Tag("repofile")],
    Discriminator(
        _dnf_tag,
        custom_error_type="dnf_variant",
        custom_error_message=(
            "the standard repos ({ name }), a COPR ({ copr }) or a .repo file ({ repofile }), one"
        ),
    ),
]


class Mise(Strict):
    name: NonEmpty | None = None  # mise's name, incl. backend prefix ("npm:pnpm", "go:…")
    version: NonEmpty = "latest"
    # extra components installed with the tool; absent means none, an empty list is a mistake
    components: Annotated[list[NonEmpty], Field(min_length=1)] = []
    # this tool's own cutoff, in place of settings.minimum_release_age; for npm: tools mise
    # forwards it to the package manager, so it bounds the whole dependency tree
    minimum_release_age: NonEmpty | None = None


class Uv(Strict):
    name: NonEmpty | None = None  # name on PyPI
    version: NonEmpty | None = None  # spelled `name@version` for `uv tool install`


def _sh_quotable(v: str) -> str:
    if any(c in v for c in '"`\\'):
        raise ValueError('rendered inside sh double quotes, so no ", ` or \\')
    return v


ShPath = Annotated[
    NonEmpty,
    AfterValidator(_sh_quotable),
    WithJsonSchema({"type": "string", "pattern": r'^[^"`\\]+$'}),
]


VERSION = "{version}"


class Upstream(Strict):
    """Installed by the project's own installer, because no package manager here can.

    The install script re-runs whenever this machine's rendered set changes; `command`
    runs only while `creates` is not an executable, so it installs and never upgrades.
    No package manager upgrades it either: `update` is how, run by `mise run
    upgrade-upstream` for each one installed here. Absent for a tool that updates itself
    unasked (mise's auto_update). The command never uninstalls.

    `version` pins it. Installers take a version each their own way (a flag, an argument, a
    URL path), so the entry writes `{version}` where its installer wants it and resolution
    fills it in. A pinned entry names the version in `creates` too, so moving the pin leaves
    `creates` missing and the next run installs; and it has no `update`, because moving the
    pin is the only upgrade.
    """

    version: NonEmpty | None = None
    command: NonEmpty  # sh, run as written; no default — an empty install is not one
    # the executable the command leaves, in sh double-quote syntax ("$HOME/.local/bin/x")
    creates: ShPath
    update: NonEmpty | None = None  # sh, run as written, only while `creates` is an executable

    @model_validator(mode="after")
    def _pin_reaches_the_commands(self) -> Upstream:
        fields = {"command": self.command, "creates": self.creates, "update": self.update or ""}
        if shell := [k for k, v in fields.items() if "${version}" in v]:
            raise ValueError(f"{shell} spell the placeholder {{version}}, not sh's ${{version}}")
        named = [k for k, v in fields.items() if VERSION in v]
        if self.version is None:
            if named:
                raise ValueError(f"{named} name {VERSION} but no version is set")
        elif missing := [k for k in ("command", "creates") if k not in named]:
            raise ValueError(f"version is set but {missing} never name {VERSION}")
        elif self.update is not None:
            raise ValueError("a pinned tool has no update: moving the version is its upgrade")
        return self

    def pinned(self) -> Upstream:
        """This entry with `{version}` filled in, as the install script runs it: placeholders
        gone, so `version` goes too (and the result still validates)."""
        if self.version is None:
            return self
        return Upstream(
            command=self.command.replace(VERSION, self.version),
            creates=self.creates.replace(VERSION, self.version),
        )


Spec = Brew | Dnf | Mise | Uv | Upstream


_VIA_BLOCKS: dict[Via, frozenset[str]] = {
    "system": frozenset({"brew", "dnf"}),
    "mise": frozenset({"mise"}),
    "uv": frozenset({"uv"}),
    "upstream": frozenset({"upstream"}),
}


class Override(Strict):
    """`{ when = <tag>, [env = <env>], <field> = <value>, … }`: replaces the backend
    configuration on machines matching `when` (and `env`, if set), in list order. Switching
    `via` starts the new backend afresh; otherwise each provided block replaces that block."""

    when: SelectorField
    env: EnvField | None = None
    via: Via | None = None
    brew: Brew | None = None
    dnf: Dnf | None = None
    mise: Mise | None = None
    uv: Uv | None = None
    upstream: Upstream | None = None

    @model_validator(mode="after")
    def _env_reaches_when(self) -> Override:
        if self.env is not None and not (set(self.env) & set(OS_ENVS[self.when.os])):
            raise ValueError(f"env {list(self.env)!r} never matches {self.when.tag!r}")
        return self

    def matches(self, t: Target) -> bool:
        return self.when.matches(t) and (self.env is None or t.env in self.env)

    def targets(self) -> list[Target]:
        return [t for t in self.when.targets() if self.env is None or t.env in self.env]


def _apply_override(pkg: Package, ov: Override) -> Package:
    target_via: Via = ov.via or pkg.via
    if bad := sorted((ov.model_fields_set & set(BACKENDS)) - _VIA_BLOCKS[target_via]):
        raise ValueError(
            f"overrides[{ov.when.tag}].{bad[0]}: no {bad[0]} block on a `via: {target_via}` package"
        )
    if ov.via is not None and ov.via != pkg.via:
        common: dict[str, Any] = {"on": pkg.on, "env": pkg.env}
        if pkg.completions:
            common["completions"] = pkg.completions
        if pkg.lazy_completions:
            common["lazy_completions"] = pkg.lazy_completions
        if pkg.skills:
            common["skills"] = pkg.skills
        match target_via:
            case "system":
                return SystemPackage(**common, brew=ov.brew or Formula(), dnf=ov.dnf or Rpm())
            case "mise":
                return MisePackage(**common, via="mise", mise=ov.mise or Mise())
            case "uv":
                return UvPackage(**common, via="uv", uv=ov.uv or Uv())
            case "upstream":
                if ov.upstream is None:
                    raise ValueError(f"overrides[{ov.when.tag}].upstream: Field required")
                return UpstreamPackage(**common, via="upstream", upstream=ov.upstream)
            case _:
                assert_never(target_via)

    match pkg:
        case SystemPackage():
            return pkg.model_copy(
                update={
                    "brew": ov.brew if ov.brew is not None else pkg.brew,
                    "dnf": ov.dnf if ov.dnf is not None else pkg.dnf,
                }
            )
        case MisePackage():
            return pkg.model_copy(update={"mise": ov.mise or pkg.mise})
        case UvPackage():
            return pkg.model_copy(update={"uv": ov.uv or pkg.uv})
        case UpstreamPackage():
            return pkg.model_copy(update={"upstream": ov.upstream or pkg.upstream})
        case _:
            assert_never(pkg)


class _Package(_Placed):
    # command -> sh command printing its zsh completion; absent means none, {} is a mistake
    completions: Annotated[dict[NonEmpty, NonEmpty], Field(min_length=1)] = {}
    # the same, for a script that is specific to the tool's version: generated on first use
    # and kept per binary, so the recipe may depend on nothing but the binary it runs
    lazy_completions: Annotated[dict[NonEmpty, NonEmpty], Field(min_length=1)] = {}
    # the skills that come with the package, on every machine it installs on, whatever the
    # backend; absent means none, an empty list is a mistake
    skills: Annotated[list[SkillSource], Field(min_length=1)] = []
    overrides: list[Override] = []

    @model_validator(mode="after")
    def _validate_package(self) -> Self:
        if both := sorted(self.completions.keys() & self.lazy_completions.keys()):
            raise ValueError(f"lazy_completions.{both[0]}: already in completions")
        if isinstance(self, SystemPackage | MisePackage | UvPackage | UpstreamPackage):
            for i, ov in enumerate(self.overrides):
                for target in ov.targets():
                    eff: Package = self
                    for prev in self.overrides[: i + 1]:
                        if prev.matches(target):
                            eff = _apply_override(eff, prev)
        return self

    def for_target(self, t: Target) -> Package:
        assert isinstance(self, SystemPackage | MisePackage | UvPackage | UpstreamPackage)
        eff: Package = self
        for ov in self.overrides:
            if ov.matches(t):
                eff = _apply_override(eff, ov)
        return eff


class SystemPackage(_Package):
    via: Literal["system"] = "system"
    brew: Brew = Formula()
    dnf: Dnf = Rpm()

    def resolve(self, key: str, system: SystemBackend) -> Resolved:
        if system == "brew":
            spec: Spec = self.brew
            name = self.brew.cask if isinstance(self.brew, Cask) else self.brew.name
        else:
            spec = self.dnf
            name = self.dnf.name
        return Resolved(
            key=key,
            name=name or key,
            spec=spec,
            completions=self.completions,
            lazy_completions=self.lazy_completions,
            skills=self.skills,
        )


class MisePackage(_Package):
    via: Literal["mise"]
    mise: Mise = Mise()

    def resolve(self, key: str, system: SystemBackend) -> Resolved:
        return Resolved(
            key=key,
            name=self.mise.name or key,
            spec=self.mise,
            completions=self.completions,
            lazy_completions=self.lazy_completions,
            skills=self.skills,
        )


class UvPackage(_Package):
    via: Literal["uv"]
    uv: Uv = Uv()

    def resolve(self, key: str, system: SystemBackend) -> Resolved:
        return Resolved(
            key=key,
            name=self.uv.name or key,
            spec=self.uv,
            completions=self.completions,
            lazy_completions=self.lazy_completions,
            skills=self.skills,
        )


class UpstreamPackage(_Package):
    via: Literal["upstream"]
    upstream: Upstream  # required: the command is the whole of the how

    def resolve(self, key: str, system: SystemBackend) -> Resolved:
        return Resolved(
            key=key,
            name=key,
            spec=self.upstream.pinned(),
            completions=self.completions,
            lazy_completions=self.lazy_completions,
            skills=self.skills,
        )


def _via(v: Any) -> str | None:
    """The discriminator: `via` of a raw line (absent means system) or of a package."""
    match v:
        case SystemPackage() | MisePackage() | UvPackage() | UpstreamPackage():
            return v.via
        case {"via": str() as via}:
            return via if via in VIAS else None
        case {"via": _}:
            return None
        case _:
            return "system"  # anything else then fails SystemPackage's validation as "not a map"


Package = Annotated[
    Annotated[SystemPackage, Tag("system")]
    | Annotated[MisePackage, Tag("mise")]
    | Annotated[UvPackage, Tag("uv")]
    | Annotated[UpstreamPackage, Tag("upstream")],
    Discriminator(
        _via,
        custom_error_type="via_invalid",
        custom_error_message=f"via must be {'|'.join(VIAS)}",
    ),
]


# --- the documents: one model per .chezmoidata file, for the JSON Schemas ---------------------


class PackagesDoc(Strict):
    packages: dict[NonEmpty, Package]


class SkillsDoc(Strict):
    skills: dict[NonEmpty, SkillGroup] = {}


class PlatformsDoc(Strict):
    platforms: dict[NonEmpty, Platform]


class MachinesDoc(Strict):
    machines: dict[NonEmpty, Machine]


class Xdg(Strict):
    """XDG base dirs relative to $HOME; .zshenv exports them, templates derive paths."""

    dataHome: NonEmpty
    stateHome: NonEmpty
    cacheHome: NonEmpty


class XdgDoc(Strict):
    xdg: Xdg


class Zsh(Strict):
    generatedCompletions: NonEmpty  # where refresh-completions writes, under $XDG_CACHE_HOME


class ZshDoc(Strict):
    zsh: Zsh


class Proxy(Strict):
    """Local sing-box HTTP proxy SSOT (sing-box config, shell alias, JetBrains ACP)."""

    listen: NonEmpty
    orbHost: NonEmpty  # how OrbStack Linux VMs reach the macOS host's sing-box
    port: Annotated[int, Field(ge=1024, le=65535)]
    noProxy: list[NonEmpty] = []


class ProxyDoc(Strict):
    proxy: Proxy


ClaudeModel = Literal["haiku", "sonnet", "opus", "fable"]  # aliases Claude Code resolves


class RoutingClass(Strict):
    """One class of delegated work: the model it runs on, the agents that serve it."""

    id: NonEmpty
    work: NonEmpty
    model: ClaudeModel
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    roles: list[NonEmpty] = []


class Routing(Strict):
    classes: list[RoutingClass] = Field(min_length=1)
    gated: list[ClaudeModel] = []  # a spawn with one asks for approval

    @model_validator(mode="after")
    def _one_home_each(self) -> Routing:
        ids = [c.id for c in self.classes]
        if dup := {i for i in ids if ids.count(i) > 1}:
            raise ValueError(f"class ids repeat: {sorted(dup)}")
        roles = [r for c in self.classes for r in c.roles]
        if dup := {r for r in roles if roles.count(r) > 1}:
            raise ValueError(f"roles in more than one class: {sorted(dup)}")
        if both := sorted({c.model for c in self.classes} & set(self.gated)):
            raise ValueError(f"gated models are some class's model: {both}")
        return self


class Claude(Strict):
    routing: Routing


class ClaudeDoc(Strict):
    claude: Claude


DOCS: dict[str, type[Strict]] = {
    "packages.toml": PackagesDoc,
    "skills.toml": SkillsDoc,
    "platforms.toml": PlatformsDoc,
    "machines.toml": MachinesDoc,
    "xdg.toml": XdgDoc,
    "zsh.toml": ZshDoc,
    "proxy.toml": ProxyDoc,
    "claude.toml": ClaudeDoc,
}


# --- resolved: what a renderer sees ------------------------------------------------------------


class Resolved(Strict):
    """One package as it installs on one machine. The only input the renderers take."""

    key: NonEmpty
    name: NonEmpty  # name on that backend (the cask's, for a cask)
    spec: Spec
    completions: dict[NonEmpty, NonEmpty]
    lazy_completions: dict[NonEmpty, NonEmpty]
    skills: list[SkillSource] = []

    @property
    def install_identity(self) -> tuple[str, str]:
        """What this package occupies on its machine, as (kind, identity)."""
        match self.spec:
            case Formula():
                return "brew formula", self.name
            case Cask():
                return "brew cask", self.name
            case Rpm() | CoprRpm() | RepofileRpm():
                return "dnf package", self.name
            case Mise():
                return "mise tool", self.name
            case Uv():
                return "uv tool", self.name
            case Upstream(creates=creates):
                return "upstream executable", creates
            case _:
                assert_never(self.spec)


class ResolvedSkill(Strict):
    """One skill as it installs on one machine. What the skill renderer takes."""

    name: NonEmpty
    repo: GithubRepo
    path: NonEmpty
    ref: NonEmpty | None
    declared: NonEmpty  # the entry that declares it, as its path in the data files


def resolve_skills(declared: str, source: SkillSource) -> list[ResolvedSkill]:
    return [
        ResolvedSkill(
            name=skill_name(p), repo=source.repo, path=p, ref=source.ref, declared=declared
        )
        for p in source.paths
    ]
