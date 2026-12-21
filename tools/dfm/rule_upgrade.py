"""Profile-local, operator-initiated DFM publication upgrades."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import date
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4

import yaml

from hermes_constants import get_hermes_home
from .config import load_dfm_config
from .contracts import RunStatus
from .errors import DFMError
from .ontology import LocalOntologyStore
from .ontology.sync import OntologySynchronizer
from .project.manifest import ManifestStore
from .project.workspace import DFMWorkspace
from .report_catalog import compile_report_catalog, freeze_report_metadata


_TEAM = "http://10.50.84.176:18000"
_DB = "dfm-ontology.sqlite3"
_BOOTSTRAP = "ontology.injection.default@2.0.0"
_BUSY = "档案正在使用。请先退出对应的桌面、后台和编辑器，再重新检查。"


def read_report_catalog(store: LocalOntologyStore) -> dict | None:
    """Project only the report catalog, with the normal snapshot consistency check."""
    identity = store.identity()
    with store._connect() as connection:
        return compile_report_catalog(connection, identity.to_dict())


def profile_guard(root: Path, *, exclusive=False, probe=False):
    """Services share this OS handle. The updater needs it exclusively until commit."""
    path = root / ".rule-upgrade.lock"
    if not probe:
        root.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            import _winapi
            import msvcrt

            # FILE_SHARE_READ for services, no sharing for an upgrade. OPEN_ALWAYS
            # creates an empty lock on first use, OPEN_EXISTING never creates.
            handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 0 if exclusive else 1,
                                        0, _winapi.OPEN_EXISTING if probe else 4, 0, 0)
            return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY), "rb")
        import fcntl

        stream = path.open("rb" if probe else "a+b")
        try:
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(stream, mode | fcntl.LOCK_NB)
        except OSError:
            stream.close()
            raise
        return stream
    except OSError as exc:
        raise DFMError("dfm_profile_busy", _BUSY) from exc


def _backend_busy(home):
    from hermes_cli.active_sessions import _prune_dead, _read_entries
    from hermes_cli.profiles import (
        _check_gateway_running, _profile_bound_backend_pids, get_active_profile_name,
    )

    return bool(_check_gateway_running(home)
                or _profile_bound_backend_pids(get_active_profile_name(), home)
                or _prune_dead(_read_entries(home / "runtime" / "active_sessions.json")))


def _busy(home, workspace):
    if (workspace.root / ".rule-upgrade.lock").exists():
        try:
            profile_guard(workspace.root, exclusive=True, probe=True).close()
        except DFMError:
            return True
    return _backend_busy(home)


def _blockers(workspace, stack):
    """Read checkpoint plus journal, without creating locks or reconciling jobs."""
    blocked = []
    for path in workspace.projects_dir.glob("dfm_*"):
        store = ManifestStore(workspace.project_dir(path.name))
        if store.lock_path.exists():
            lock = stack.enter_context(store.lock_path.open("rb"))
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                blocked.append(f"{path.name} 正在编辑")
                continue
        manifest = store._load_unlocked()
        # A registered input can be waiting for this upgrade before discovery.
        # Never exempt a real parked run, even when its worker is no longer live.
        for run in manifest.runs:
            if run.status in (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.REPORTING):
                blocked.append(f"{path.name}/{run.run_id} {run.stage or run.status.value}")
        if (any(edit.get("status") == "pending" for edit in manifest.geometry_edits)
                or manifest.capabilities.get("review_save_failure")):
            blocked.append(f"{path.name} 未完成编辑")
    return blocked


def _read_profile(path):
    from hermes_cli import config, managed_scope

    raw = path.read_bytes() if path.exists() else b""
    local = yaml.safe_load(raw.decode("utf-8-sig")) or {}
    managed = managed_scope.load_managed_config() or {}
    merged = config._deep_merge(config.DEFAULT_CONFIG, local)
    effective = config._deep_merge(config._expand_env_vars(merged), config._expand_env_vars(managed))
    source = "默认值"
    for label, layer in (("config.yaml 显式设置", local), ("受管策略", managed)):
        if "enabled" in ((layer.get("dfm") or {}).get("report") or {}):
            source = label
    return raw, load_dfm_config(effective), source


def _replace_pin(raw, old, target):
    """Change one literal scalar, retaining BOM, quoting, line endings and comments."""
    from hermes_cli import config, managed_scope

    if config.is_managed() or managed_scope.is_key_managed("dfm.ontology.pinned_snapshot_id"):
        raise ValueError("固定版本由管理员管理，请联系管理员更新。")
    text = raw.decode("utf-8")
    node = yaml.compose(text, Loader=yaml.SafeLoader)
    for key in ("dfm", "ontology", "pinned_snapshot_id"):
        children = [item for name, item in node.value if name.value == key]
        if len(children) != 1:
            raise ValueError("无法唯一定位固定版本，请检查 config.yaml。")
        node = children[0]
    start, end = node.start_mark.index, node.end_mark.index
    if text[start:end] not in (old, f"'{old}'", f'"{old}"'):
        raise ValueError("固定版本不是普通文本，请检查环境变量或 YAML 引用。")
    result = text[:start] + text[start:end].replace(old, target) + text[end:]
    expected = config._deep_merge(yaml.safe_load(text), {
        "dfm": {"ontology": {"pinned_snapshot_id": target}},
    })
    if yaml.safe_load(result) != expected:
        raise ValueError("检测到其他配置将被改变，已拒绝更新。")
    return result.encode("utf-8")


def _version(snapshot_id, series):
    match = re.fullmatch(re.escape(series) + r"@V([0-9]+)\.([0-9]+)\.([0-9]+)", snapshot_id)
    if not match:
        raise ValueError("发布版本或规则系列不符。")
    return tuple(map(int, match.groups()))


def _check_rules(store):
    compiled = store.compile(store.identity().process, {}, [])
    freeze_report_metadata(compiled.report_catalog, snapshot_id=compiled.identity.snapshot_id,
                           snapshot_sha256=compiled.identity.content_sha256)


def _current(cache):
    store = LocalOntologyStore(cache / _DB)
    if not store.path.exists():
        print("当前安装　无")
        return None
    identity = store.identity()
    try:
        _check_rules(store)
        state = "编译和报告分类兼容"
    except DFMError:
        state = "规则或新报告分类不兼容"
    print(f"当前安装　{identity.snapshot_id}  SHA-256 {identity.content_sha256}  {state}")
    return identity


def _candidate(config, cache, current, root):
    store = LocalOntologyStore(root / _DB)
    sync = OntologySynchronizer(store=store, root=root, config=config)
    meta = sync._get_latest()
    target = meta["snapshot_id"]
    digest = meta["content_sha256"]
    print(f"最新发布　{target}  SHA-256 {digest}")
    if meta["status"] != "released" or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("发布状态或摘要无效。")
    revoked = meta["revoked_snapshot_ids"]
    if not isinstance(revoked, list) or not all(isinstance(item, str) for item in revoked):
        raise ValueError("撤销清单无效。")
    local_revocations = cache / "revocations.json"
    if local_revocations.exists():
        previous = json.loads(local_revocations.read_bytes())
        if not isinstance(previous, list) or not all(isinstance(item, str) for item in previous):
            raise ValueError("本地撤销清单无效。")
        revoked = sorted(set(revoked).union(previous))
    if target in revoked:
        raise ValueError("目标规则包已撤销。")
    series = meta["rule_set_code"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", series) or meta["process"] != config.ontology_process:
        raise ValueError("规则系列或工艺不匹配。")
    version = _version(target, series)
    if target != f"{series}@{meta['rule_set_version']}":
        raise ValueError("发布身份与版本不一致。")
    pin = config.ontology_pinned_snapshot_id
    if pin and version < _version(pin, series):
        raise ValueError("拒绝降低固定版本。")
    if current and current.snapshot_id != _BOOTSTRAP:
        if any(getattr(current, k) != meta[k] for k in ("process", "rule_set_code", "scope_type", "scope_key")):
            raise ValueError("与当前工艺、规则系列或作用域不一致。")
        if current.snapshot_id != f"{series}@{current.rule_set_version}":
            raise ValueError("当前安装身份与规则版本不一致。")
        if version < _version(current.snapshot_id, series):
            raise ValueError("拒绝降低已安装版本。")
        if current.snapshot_id == target and current.content_sha256 != digest:
            raise ValueError("相同版本的摘要发生变化。")
    elif (meta["scope_type"], meta["scope_key"]) != ("system", "default"):
        raise ValueError("缺少同作用域的本地安装依据，请联系管理员。")
    url = f"{_TEAM}/v1/dfm/publications/{target}/artifact"
    if meta["artifact_url"] != url:
        raise ValueError("下载地址不属于目标发布。")
    existing = cache / "packages" / f"{target}.json"
    if existing.exists() and LocalOntologyStore.validate_package(existing) != digest:
        raise ValueError("本地同名归档与发布摘要不一致。")
    payload, headers = sync._download(url)
    sync._verify_hash(payload, digest)
    if (headers.get("X-DFM-Content-SHA256", digest) != digest or
            payload["schema_version"] != meta["schema_version"]):
        raise ValueError("下载摘要或 Schema 不匹配。")
    store.install_package(payload)
    installed = store.identity()
    if any(getattr(installed, k) != meta[k] for k in installed.to_dict() if k != "published_at"):
        raise ValueError("下载内容与发布身份不一致。")
    _check_rules(store)
    sync._archive(payload)
    sync._write_json(sync.revocations_path, sorted(revoked))
    print("候选兼容　摘要、Schema、规则编译和报告分类校验通过")
    return installed, sync, meta


def _render_probe(root, version):
    from .reporting.fact_renderer import render_fact_document

    document = {
        "schema_version": "dfm.report-document/v2",
        "report": {"public_id": "DFM-" + "0" * 24, "display_name": "规则检查",
                   "analysis_date": date.today().isoformat(), "ruleset_label": version},
        "categories": [], "issues": [], "evidence": [],
    }
    render_fact_document(document, root, include_black_pdf=False)


def _atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{uuid4().hex}.tmp")
    try:
        with temp.open("xb") as stream:
            temp.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o600)
            stream.write(content)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _install(home, workspace, profile, candidate, target, replacement):
    cache = workspace.ontology_dir
    path = home / "config.yaml"
    backup = home / "backups" / f"dfm-rules-{uuid4().hex}"
    backup.mkdir(mode=0o700, parents=True)
    if path.exists():
        shutil.copy2(path, backup / "config.yaml")
    if cache.exists():
        shutil.copytree(cache, backup / "ontology", symlinks=True)
    print(f"升级前备份　{backup}")
    rollback = []
    try:
        files = [Path("packages") / f"{target.snapshot_id}.json", Path("revocations.json"), Path(_DB)]
        for relative in files:
            output = cache / relative
            _atomic_write(output, (candidate / relative).read_bytes())
            rollback.append((output, backup / "ontology" / relative))
        if _read_profile(path) != profile:
            raise ValueError("配置已变化，请重新检查。")
        if replacement is not None:
            _atomic_write(path, replacement)
            rollback.append((path, backup / "config.yaml"))
        installed = LocalOntologyStore(cache / _DB)
        effective = _read_profile(path)[1]
        expected_pin = target.snapshot_id if profile[1].ontology_pinned_snapshot_id else ""
        if installed.identity() != target or effective.ontology_pinned_snapshot_id != expected_pin:
            raise ValueError("安装后版本校验失败。")
        _check_rules(installed)
    except BaseException:
        for output, original in reversed(rollback):
            if original.exists():
                _atomic_write(output, original.read_bytes())
            else:
                output.unlink(missing_ok=True)
        for relative in ("ontology/packages", "ontology"):
            if not (backup / relative).exists() and (workspace.root / relative).is_dir():
                (workspace.root / relative).rmdir()
        print("安装失败，已恢复升级前配置和规则缓存。")
        raise


def _upgrade(check, diagnostics):
    home = get_hermes_home().resolve()
    path = home / "config.yaml"
    workspace = DFMWorkspace()
    cache = workspace.ontology_dir
    print(f"档案　{home}")
    profile = _read_profile(path)
    raw, config, source = profile
    pin = config.ontology_pinned_snapshot_id
    endpoint = config.ontology_endpoint
    host = urlsplit(endpoint).hostname
    label = f"自定义（{host or '地址已隐藏'}）" if endpoint else "未配置"
    print(f"规则源　{endpoint if endpoint == _TEAM else label}")
    print(f"模式　固定 {pin}" if pin else "模式　跟随")
    print(f"新报告　dfm.report.enabled={str(config.report_enabled).lower()}（{source}）")
    if not config.report_enabled:
        print("显式关闭将原样保留。旧版 hermes config edit 也可能写入 false，无法区分写入原因。")
    current = _current(cache)
    busy = _busy(home, workspace)
    print("后台　正在使用档案" if busy else "后台　未发现档案占用")
    with ExitStack() as locks:
        blockers = _blockers(workspace, locks)
    print("未完成分析或活动编辑　" + ("，".join(blockers) if blockers else "无"))
    status = diagnostics()
    print("Playwright　" + ("已安装" if status["playwright_installed"] else "缺失"))
    print("Chromium　" + ("可用" if status["chromium_usable"] else "不可用"))
    if endpoint != _TEAM:
        print("不自动改动未配置或自定义规则源。请联系管理员确认 dfm.ontology.endpoint 和已批准的发布包。")
        return 1
    if not check and (busy or blockers):
        print(_BUSY if busy else "请先处理以上分析或编辑。")
        return 1
    with TemporaryDirectory(prefix="dfm-check-") as directory:
        scratch = Path(directory)
        candidate = scratch / "ontology"
        target, sync, meta = _candidate(config, cache, current, candidate)
        if not status["ready"]:
            print("新报告运行条件不满足。请在当前 Hermes 环境补齐 Playwright 和 Chromium 后重试。")
            return 1
        _render_probe(scratch / "report", target.rule_set_version)
        print("新报告运行条件　隔离 HTML 和 PDF 渲染通过")
        if check:
            return 0
        if current == target and (not pin or pin == target.snapshot_id):
            sync_local = OntologySynchronizer(store=LocalOntologyStore(cache / _DB), root=cache, config=config)
            if (sync_local.ensure_current_valid(target.content_sha256)
                    and sync_local.revoked_snapshot_ids() == sync.revoked_snapshot_ids()):
                print("当前已安装最新正式版本，无需更新。")
                return 0
        replacement = None
        if pin:
            if pin != target.snapshot_id:
                replacement = _replace_pin(raw, pin, target.snapshot_id)
            prompt = f"确认已关闭该档案后台，按固定模式从 {pin} 同步至 {target.snapshot_id}？[y/N] "
            if input(prompt).strip().lower() not in ("y", "yes", "是"):
                print("已取消，未修改配置和缓存。")
                return 1
        if any(item.is_symlink() or item.resolve() != item for item in
               (path, home / "backups", workspace.root, cache, cache / "packages",
                cache / "revocations.json", cache / _DB, cache / "packages" / f"{target.snapshot_id}.json")):
            raise ValueError("档案包含外部重定向，请联系管理员。")
        # The confirmation prompt may have remained open across a revocation.
        if sync._get_latest() != meta:
            raise ValueError("最新发布或撤销清单已变化，请重新检查。")
        with profile_guard(workspace.root, exclusive=True), ExitStack() as locks:
            if (_backend_busy(home) or _read_profile(path) != profile or _current(cache) != current
                    or _blockers(workspace, locks)):
                raise ValueError("档案已变化或存在未完成分析，请重新检查。")
            _install(home, workspace, profile, candidate, target, replacement)
    print(f"已安装　{target.snapshot_id}  SHA-256 {target.content_sha256}")
    print("请从原入口重启，在原档案执行 hermes dfm upgrade-rules --check，核对当前安装摘要和新报告运行条件。")
    return 0


def upgrade_rules(*, check, diagnostics):
    """Do not leak private configuration values or arbitrary server error bodies."""
    try:
        return _upgrade(check, diagnostics)
    except DFMError as error:
        print(f"检查或升级失败（{error.code}）　{error.message}")
    except (OSError, yaml.YAMLError, EOFError, KeyError, TypeError, AttributeError, UnicodeError) as error:
        print(f"无法确认配置、发布包或安装状态（{type(error).__name__}），请核对档案及备份。")
    except ValueError as error:
        print(f"无法升级　{error}")
    return 1
