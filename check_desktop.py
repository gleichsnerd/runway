"""Local browser integration test with synthetic board, host SDK shim and actual API.
Run as python3 -B -m check_desktop. Requires Playwright and React UMD.
"""
import json
import os
from pathlib import Path
from time import monotonic
from playwright.sync_api import sync_playwright
from test_desktop import PREFIX, ROOT, Screen


ORIGIN = 'http://localhost'
PLUGIN = f'{ORIGIN}/plugin.js'
SDK = """export const host={state:{profile:'demo'},navigate:p=>window.nav=p}, useValue=x=>x,
ROUTES_AREA='routes', SIDEBAR_NAV_AREA='nav';"""
REACT = """export const {createElement,useState,useEffect,useLayoutEffect,useRef,useSyncExternalStore}=React;"""
BOOT = """async () => {
  const {default:plugin} = await import('/plugin.js');
  const registrations = [], slots = {};
  const ctx={register:x=>{registrations.push(x);slots[x.area]=x},rest:async(p,o={})=>{
    const r=await fetch('/api/plugins/staff-runway'+p,{method:o.method,body:JSON.stringify(o.body),headers:{'Content-Type':'application/json'}});
    if(!r.ok)throw Error(`Error invoking remote method 'hermes:api': Error: ${r.status}: ${await r.text()}`);return r.json()}};
  plugin.register(ctx);
  ReactDOM.createRoot(document.querySelector('#app')).render(slots.routes.render());
  return registrations.map(({id,area,data})=>[id,area,data.path]);
}"""
RECEIVED = 'Received for planning. No work has been approved.'
UNCONFIRMED = "Couldn't confirm receipt. Sending again won't create a duplicate."


def unicode_probe(page, source):
    """Read the existing lexical functions without rewriting or exporting the ESM."""
    line, = [n for n, text in enumerate(source.decode().splitlines()) if 'const clean=tidy(draft)' in text]
    session = page.context.new_cdp_session(page)
    session.send('Debugger.enable')
    bp = session.send('Debugger.setBreakpointByUrl', {'url': PLUGIN, 'lineNumber': line})
    blocked = []

    def probe(event):
        try:
            result = session.send('Debugger.evaluateOnCallFrame', {
                'callFrameId': event['callFrames'][0]['callFrameId'], 'returnByValue': True,
                'expression': """(() => { const out = [];
                for (let i = 0; i < 0x110000; i++) {
                  if (i >= 0xd800 && i <= 0xdfff) { out.push(i); continue }
                  const c = String.fromCodePoint(i)
                  if (tidy(c) && hidden(c)) out.push(i) }
                return out })()""",
            })
            blocked.extend(result['result']['value'])
        finally:
            session.send('Debugger.removeBreakpoint', {'breakpointId': bp['breakpointId']})
            session.send('Debugger.resume')

    session.on('Debugger.paused', probe)
    return blocked


def check():
    fixture = Screen('test_page')
    fixture.setUp()
    try:
        source = (ROOT / 'desktop/plugin.js').read_bytes()
        scripts = Path(os.environ.get('REACT_UMD_ROOT', '/usr/share/nodejs'))
        with sync_playwright() as engine:
            browser = engine.chromium.launch()
            page = browser.new_page(viewport={'width': 1040, 'height': 810})
            page.set_default_timeout(4000)
            errors = []
            page.on('pageerror', lambda err: errors.append(str(err)))
            browser_calls = []
            page.on('request', lambda req: browser_calls.append((req.method, req.url.removeprefix(ORIGIN + PREFIX)))
                    if req.url.startswith(ORIGIN + PREFIX + '/') else None)

            wire = []

            def request(req):
                path = req.url.removeprefix(ORIGIN + PREFIX)
                response = fixture.client.request(req.method, path, content=req.post_data,
                                                  headers={'Content-Type': 'application/json'})
                wire.append((req.method, path, response.status_code, response.headers.get('Cache-Control')))
                return response

            def serve(route):
                req = route.request
                if req.url == ORIGIN + '/':
                    html = '<script type="importmap">{"imports":{"@hermes/plugin-sdk":"/sdk.js","react":"/react.js"}}</script><div id="app"></div>'
                    return route.fulfill(body=html, content_type='text/html')
                modules = {PLUGIN: source, ORIGIN + '/sdk.js': SDK, ORIGIN + '/react.js': REACT}
                if req.url in modules:
                    return route.fulfill(body=modules[req.url], content_type='text/javascript')
                if req.url not in (ORIGIN+PREFIX+'/overview', ORIGIN+PREFIX+'/ideas'):
                    return route.abort()
                response = request(req)
                route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))

            page.route('**/*', serve)
            page.goto('http://localhost/')
            for name in ('react','react-dom'):
                page.add_script_tag(path=str(scripts / name / 'umd' / (name+'.production.min.js')))
            page.add_style_tag(content='body{font-family:system-ui;--border:#ddd;--accent:#eee;--muted-foreground:#555}')
            assert page.evaluate(BOOT) == [['workspace','routes','/runway'],['navigation','nav','/runway']]
            page.get_by_role('heading', name='View unavailable').wait_for()
            assert not wire  # No default provider and no auto-fallback to the pin.
            # Exhaustively compare the actual module's character rule with the server.
            import intake
            blocked = unicode_probe(page, source)
            page.get_by_role('button', name='Open pinned workspace').click()
            page.get_by_text('Claimed · no bind').wait_for()
            page_blocks = set(blocked)
            server_rejects = {i for i in range(0x110000)
                              if not chr(i).isspace() and not intake.acceptable(chr(i))}
            assert page_blocks == server_rejects, (len(page_blocks - server_rejects), len(server_rejects - page_blocks))
            assert 'CANARY' not in page.locator('body').inner_text()
            def click(name):
                page.get_by_role('button', name=name, exact=True).click()

            def view(name):
                page.locator('.stats button', has_text=name).click()
            view('Needs review')
            page.get_by_text('Held', exact=True).wait_for()
            view('History')
            page.get_by_text('Checked', exact=True).wait_for()
            click('+ Submit idea')
            assert page.locator('form textarea').count() == 1 and page.locator('form input').count() == 0
            box, send = page.get_by_label('Your idea'), page.get_by_role('button', name='Send to planner')
            box.fill('\U0001F680' * 130)
            page.get_by_text('130/256').wait_for()
            assert send.is_enabled()
            box.fill('hidden\u200bcharacter')
            page.get_by_text('Remove hidden characters to send').wait_for()
            assert send.is_disabled()
            for odd in ('private\ue000use', 'non\ufffechar'):
                box.fill(odd)
                page.get_by_text('Remove hidden characters to send').wait_for()
                assert send.is_disabled()
            box.fill('Server says no')
            page.route('**/ideas', lambda route: route.fulfill(status=400, body='{}',
                       content_type='application/json'), times=1)
            click('Send to planner')
            page.get_by_text('Runway rejected this idea. Edit it, then send again.').wait_for()
            assert box.input_value() == 'Server says no'
            # Newer-Unicode residual: the server names the character it refused.
            page.route('**/ideas', lambda route: route.fulfill(status=400, content_type='application/json',
                       body='{"detail":"Contains a character Runway can\'t accept (U+20C1)"}'), times=1)
            click('Send to planner')
            page.get_by_text("Runway can't accept the character U+20C1. Remove it, then send again.").wait_for()
            # Any other server text is never shown verbatim.
            page.route('**/ideas', lambda route: route.fulfill(status=400, content_type='application/json',
                       body='{"detail":"<b>CANARY</b> (U+20C1)"}'), times=1)
            click('Send to planner')
            page.get_by_text('Runway rejected this idea. Edit it, then send again.').wait_for()
            assert 'CANARY' not in page.locator('body').inner_text()
            page.route('**/ideas', lambda route: route.fulfill(status=409, body='{}',
                       content_type='application/json'), times=1)
            click('Send to planner')
            page.get_by_text('The inbox needs reconciliation before new ideas can be saved. Your draft is still here.').wait_for()
            # A failed scope read cannot preserve a potentially foreign draft.
            page.route('**/ideas', lambda route: route.abort(), times=1)
            page.route('**/overview', lambda route: route.abort(), times=1)
            click('Send to planner')
            page.get_by_role('alert').wait_for()
            assert box.count() == 0 and 'Server says no' not in page.locator('body').inner_text()
            assert page.get_by_role('button', name='+ Submit idea').count() == 0
            click('Refresh')
            click('+ Submit idea')
            assert box.input_value() == ''
            box.fill('Server says no')
            # A lost response with a valid, unchanged scope retains a retryable draft.
            attempts = []

            def pre_write_loss(route):
                attempts.append(route.request.post_data)
                route.abort()

            page.route('**/ideas', pre_write_loss, times=2)
            for _ in range(2):
                click('Send to planner')
                page.get_by_text(UNCONFIRMED).wait_for()
                assert box.input_value() == 'Server says no'
            assert len(attempts) == 2 and attempts[0] == attempts[1]
            assert not (fixture.space / 'Intake').exists()
            box.fill('Price in \u20c1 riyal')
            click('Send to planner')
            page.get_by_text('Price in \u20c1 riyal').wait_for()
            click('+ Submit idea')
            box.fill('Server says no')
            # Commit through the actual mounted ASGI route before discarding the ACK.
            committed = []
            begin = len(wire)
            request_start = len(browser_calls)
            items = fixture.space / 'Intake' / 'items'
            before = {p.name for p in items.glob('*.json')}
            board = fixture.db.read_bytes()

            def lost(route):
                req = route.request
                response = request(req)
                result = response.json()
                assert response.status_code == 200 and result['authorized'] is False
                path = items / (result['key'] + '.json')
                payload, raw = json.loads(req.post_data), json.loads(path.read_bytes())
                assert (raw['item'], raw['need']) == (payload['item'], payload['idea'])
                assert raw['need'] == 'Server says no'
                committed.append(path.name)
                route.abort()

            page.route('**/ideas', lost, times=1)
            click('Send to planner')
            page.get_by_text(RECEIVED).or_(page.get_by_text(UNCONFIRMED)).wait_for()
            assert len(committed) == 1 and {p.name for p in items.glob('*.json')} - before == set(committed)
            assert fixture.db.read_bytes() == board
            assert wire[begin:] == [('POST','/ideas',200,None),('GET','/overview',200,'no-store')], wire[begin:]
            assert browser_calls[request_start:] == [('POST','/ideas'),('GET','/overview')]
            ideas = fixture.client.get('/overview').json()['ideas']
            assert len(ideas) == 2
            raw = json.loads((items / committed[0]).read_bytes())
            receipt, = (idea for idea in ideas if idea['id'] == Path(committed[0]).stem)
            assert (receipt['item'], receipt['need'], receipt['opened']) == (raw['item'], raw['need'], raw['opened'])
            assert not list((items.parent / 'receipts').glob('*.json'))
            assert not errors, errors
            if page.get_by_text(UNCONFIRMED).count():
                assert box.input_value() == 'Server says no'
                raise AssertionError('RECEIPT BEHAVIORAL RED: one committed original, no resend, but exact readback left the draft unconfirmed')
            assert box.count() == 0
            print('Receipt: POST 200 committed one item, bare GET 200/no-store confirmed original; no resend; draft cleared')
            click('+ Submit idea')
            page.get_by_label('Your idea').fill('Preview dependencies\nbefore picking a blocker')
            click('Send to planner')
            page.get_by_text('Preview dependencies before picking a blocker').wait_for()
            assert page.locator('nav').count() == 0
            assert page.locator('.stats button').count() == 5
            assert len(fixture.client.get('/overview').json()['ideas']) == 3

            # The recovery GET may predate a delayed commit. A newer, already
            # started read gets one chance to prove the same attempt.
            held, original = [], []

            def hold(route):
                held.append((route, request(route.request)))

            def delay_write(route):
                original.append(route.request.post_data)
                route.abort()

            def wait_for_read(count):
                deadline = monotonic() + 4
                while len(held) < count and monotonic() < deadline:
                    page.evaluate('true')  # Pump Playwright's route events, not their responses.
                assert len(held) == count

            def deliver(pair):
                route, response = pair
                route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))

            page.route('**/ideas', delay_write, times=1)
            page.route('**/overview', hold, times=2)
            click('+ Submit idea')
            box.fill('Watch a superseded receipt read')
            click('Send to planner')
            wait_for_read(1)
            payload, = original
            attempt = json.loads(payload)
            assert all(idea['item'] != attempt['item'] for idea in held[0][1].json()['ideas'])
            commit = fixture.client.post('/ideas', content=payload, headers={'Content-Type': 'application/json'})
            assert commit.status_code == 200 and commit.json()['authorized'] is False
            click('Refresh')
            wait_for_read(2)
            deliver(held[0])
            page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
            assert box.is_disabled() and not page.get_by_text(UNCONFIRMED).count()
            deliver(held[1])
            page.get_by_text(RECEIVED).wait_for()
            assert box.count() == 0 and len(fixture.client.get('/overview').json()['ideas']) == 4

            page.set_viewport_size({'width':375,'height':730})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth && document.querySelector(".rw5").scrollWidth <= innerWidth')
            click('Open Kanban')
            assert page.evaluate('window.nav') == '/kanban'
            (fixture.root / 'desktop.json').unlink()
            click('Refresh')
            page.get_by_role('alert').wait_for()
            assert page.get_by_role('button', name='Refresh', exact=True).evaluate('(button)=>button===document.activeElement')
            assert page.get_by_role('button', name='+ Submit idea').count() == 0
            assert not errors, errors
            print('PIN TRACE ' + json.dumps({'wire': wire, 'browser_calls': browser_calls}, sort_keys=True))
            browser.close()
            print('PASS: navigation, scope, worker bind, holds, history, submission, mobile width, unavailable backend')
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    check()
