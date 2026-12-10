"""Force the cold-cache workspace read to finish before the renderer's first assignment."""
import json
import re

_WORKBENCH = re.compile(r'/out/vs/code/browser/workbench/workbench(?:\.factory-[0-9a-f]{64})?\.js(?:\?.*)?$')
_GATE = 'globalThis.__factoryWorkspaceOrder'


def _instrument(script):
    def insert(anchor, replacement):
        nonlocal script
        count = script.count(anchor)
        if count != 1:
            raise ValueError(f'Expected one workspace test hook at {anchor!r}, found {count}. Check the pinned code-server bundle.')
        script = script.replace(anchor, replacement)

    # Let the real cached constructor return its snapshot while the real provider is loading.
    create = 'async createMultiFolderWorkspace(e){'
    insert(create, '''async createMultiFolderWorkspace(e) {
        if (e.configPath.path !== "/workspace/controls.code-workspace") return this.fixtureCreateWorkspace(e);
        const gate = globalThis.__factoryWorkspaceOrder = {
            id: e.id, snapshotReady: Promise.withResolvers(), updateDone: Promise.withResolvers()
        };
        const snapshot = await this.fixtureCreateWorkspace(e);
        gate.snapshotReady.resolve();
        await gate.updateDone.promise;
        gate.callbackBeforeAssignment = !this.workspace;
        return snapshot;
    } async fixtureCreateWorkspace(e) {''')
    publish = 'this.doInitialize(t),this.onDidWorkspaceConfigurationChange(!1,!0)'
    insert(publish, f'await ({_GATE}?.id===e.id ? {_GATE}.snapshotReady.promise : undefined),{publish}')
    # The pinned upstream build queues the update and awaits it; older prepared
    # builds attach a promise callback. Signal only after the real update finishes.
    callbacks = (
        ('this.onWorkspaceConfigurationChanged(h).then(()=>{',
         f'this.onWorkspaceConfigurationChanged(h).then(()=>{{{_GATE}?.updateDone.resolve();'),
        ('await this.onWorkspaceConfigurationChanged(h),this.workspace&&',
         f'await this.onWorkspaceConfigurationChanged(h),{_GATE}?.updateDone.resolve(),this.workspace&&'),
    )
    count = sum(script.count(anchor) for anchor, _ in callbacks)
    if count != 1:
        raise ValueError(f'Expected one workspace callback test hook, found {count}. '
                         'Check the pinned code-server bundle.')
    for anchor, replacement in callbacks:
        if anchor in script:
            insert(anchor, replacement)
            break

    # Observe the arguments to the unmodified assignment and let it perform the repair.
    assignments = re.findall(r'async updateWorkspaceAndInitializeConfiguration\(e,t(?:,i=!1,n=!1)?\)\{', script)
    if len(assignments) != 1:
        raise ValueError(f'Expected one workspace assignment test hook, found {len(assignments)}. '
                         'Check the pinned code-server bundle.')
    assign = assignments[0]
    insert(assign, assign + '''
        const gate = globalThis.__factoryWorkspaceOrder;
        if (gate?.id === e.id) gate.observed = {
            cachedFolders: e.folders.length, cachedInitialized: e.initialized,
            liveFolders: this.workspaceConfiguration.getFolders().length,
            liveInitialized: this.workspaceConfiguration.initialized,
            callbackBeforeAssignment: gate.callbackBeforeAssignment, firstAssignment: !this.workspace
        };
    ''')
    return script


def gate_workspace_initialization(page):
    """Install before navigation; call the returned check after navigation, before UI assertions."""
    from playwright.sync_api import Error, TimeoutError

    def serve(route):
        try:
            response = route.fetch()
            try:
                if not response.ok:
                    raise ValueError(f'Workbench module request returned HTTP {response.status}')
                script = _instrument(response.text())
            finally:
                response.dispose()
        except (Error, ValueError) as error:
            script = f'{_GATE} = {{error: {json.dumps(str(error))}}};'
        route.fulfill(content_type='application/javascript', headers={'cache-control': 'no-store'}, body=script)

    page.route(_WORKBENCH, serve)

    def verify():
        try:
            marker = page.wait_for_function(
                f'() => {_GATE}?.observed || {_GATE}?.error', timeout=60000).json_value()
        except TimeoutError as error:
            state = page.evaluate(f'() => Object.keys({_GATE} || {{}})')
            raise AssertionError(f'Workspace never reached its first assignment after the live callback. Gate fields: {state}') from error
        finally:
            page.unroute(_WORKBENCH, serve)
        expected = dict(cachedFolders=0, cachedInitialized=False, liveFolders=2, liveInitialized=True,
                        callbackBeforeAssignment=True, firstAssignment=True)
        assert marker == expected, f'Expected the live two-folder configuration to overtake the empty cached workspace, got {marker}'
        return marker

    return verify
