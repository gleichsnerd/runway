"""Local browser integration test with synthetic board, host SDK shim and actual API.
Run as python3 -B -m check_desktop. Requires Playwright and React UMD.
"""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright
from test_desktop import Screen


def check():
    fixture = Screen('test_page')
    fixture.setUp()
    try:
        source = (Path(__file__).parent / 'desktop/plugin.js').read_text()
        scripts = Path(os.environ.get('REACT_UMD_ROOT', '/usr/share/nodejs'))
        with sync_playwright() as engine:
            browser = engine.chromium.launch()
            page = browser.new_page(viewport={'width': 1040, 'height': 810})
            page.set_default_timeout(4000)
            errors = []
            page.on('pageerror', lambda err: errors.append(str(err)))

            def serve(route):
                req = route.request
                if req.url == 'http://localhost/':
                    return route.fulfill(body='<div id="app"></div>', content_type='text/html')
                if req.url not in ('http://localhost/overview','http://localhost/ideas'):
                    return route.abort()
                response = fixture.client.request(req.method, req.url.split('localhost')[1],
                    content=req.post_data, headers={'Content-Type':'application/json'})
                route.fulfill(status=response.status_code,body=response.content,content_type='application/json')

            page.route('**/*', serve)
            page.goto('http://localhost/')
            for name in ('react','react-dom'):
                page.add_script_tag(path=str(scripts / name / 'umd' / (name+'.production.min.js')))
            page.add_style_tag(content='body{font-family:system-ui;--border:#ddd;--accent:#eee;--muted-foreground:#555}')
            shim = '''const host={state:{profile:'demo'},navigate:p=>window.nav=p}, useValue=x=>x,
              ROUTES_AREA='routes', SIDEBAR_NAV_AREA='nav';
              const {createElement:el,useState,useEffect,useLayoutEffect,useRef,useSyncExternalStore}=React;
              const slots={}; const ctx={register:x=>slots[x.area]=x,rest:async(p,o={})=>{
                const r=await fetch(p,{method:o.method,body:JSON.stringify(o.body),headers:{'Content-Type':'application/json'}});
                // Worst case of the real host: Electron IPC keeps only the message
                // "<status>: <body>" from api-transport's httpStatusError.
                if(!r.ok)throw Error(`Error invoking remote method 'hermes:api': Error: ${r.status}: ${await r.text()}`);return r.json()}};
            '''
            body = '\n'.join(source.splitlines()[2:]).replace('export default {','const plugin={')
            page.add_script_tag(content=shim+body+'''\nplugin.register(ctx);window.slots=slots;
                ReactDOM.createRoot(document.querySelector('#app')).render(slots.routes.render());''')
            assert page.evaluate('slots.nav.data.path') == '/runway'
            # Character-rule parity over every code point: the page must block exactly what
            # the server rejects, on this browser's Unicode version.
            import intake
            page_blocks = set(page.evaluate('''(() => { const out = [];
                for (let i = 0; i < 0x110000; i++) {
                  if (i >= 0xd800 && i <= 0xdfff) { out.push(i); continue }
                  const c = String.fromCodePoint(i)
                  if (tidy(c) && hidden(c)) out.push(i) }
                return out })()'''))
            server_rejects = {i for i in range(0x110000)
                              if not chr(i).isspace() and not intake.acceptable(chr(i))}
            assert page_blocks == server_rejects, (len(page_blocks - server_rejects), len(server_rejects - page_blocks))
            page.get_by_role('button', name='Open pinned workspace').click()
            page.get_by_text('Claimed · no bind').wait_for()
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
            page.route('**/ideas', lambda route: route.abort(), times=1)
            click('Send to planner')
            page.get_by_text("Couldn't confirm receipt. Sending again won't create a duplicate.").wait_for()
            assert box.input_value() == 'Server says no'
            box.fill('Price in \u20c1 riyal')
            click('Send to planner')
            page.get_by_text('Price in \u20c1 riyal').wait_for()
            click('+ Submit idea')
            box.fill('Server says no')
            # Lost confirmation: the server stored it, but the reply never arrived.
            def lost(route):
                fixture.client.post('/ideas', content=route.request.post_data,
                                    headers={'Content-Type': 'application/json'})
                route.abort()
            page.route('**/ideas', lost, times=1)
            click('Send to planner')
            page.get_by_text('Received for planning. No work has been approved.').wait_for()
            assert len(fixture.client.get('/overview').json()['ideas']) == 2
            click('+ Submit idea')
            page.get_by_label('Your idea').fill('Preview dependencies\nbefore picking a blocker')
            click('Send to planner')
            page.get_by_text('Preview dependencies before picking a blocker').wait_for()
            assert page.locator('nav').count() == 0
            assert page.locator('.stats button').count() == 5
            assert len(fixture.client.get('/overview').json()['ideas']) == 3
            page.set_viewport_size({'width':375,'height':730})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth && document.querySelector(".rw5").scrollWidth <= innerWidth')
            click('Open Kanban')
            assert page.evaluate('window.nav') == '/kanban'
            (fixture.root / 'desktop.json').unlink()
            click('Refresh')
            page.get_by_role('alert').wait_for()
            assert page.get_by_role('button', name='+ Submit idea').count() == 0
            assert not errors, errors
            browser.close()
            print('PASS: navigation, scope, worker bind, holds, history, submission, mobile width, unavailable backend')
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    check()
