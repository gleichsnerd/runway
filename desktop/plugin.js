import { host, useValue, ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'
import { createElement as el, useState, useEffect, useLayoutEffect, useRef, useSyncExternalStore } from 'react'

const aliasCss = `
.rw5 .alias-lookup{border-top:1px solid var(--border);margin-top:16px;padding-top:12px;overflow-wrap:anywhere}
.rw5 .alias-lookup h3{font-size:14px;margin:0}.rw5 .alias-lookup label{margin:0 0 5px}
.rw5 .alias-lookup input{width:13em;max-width:100%}.rw5 .alias-lookup form{margin:8px 0}
`

function createAliasLookup({el, useState, useRef, div, button, viewPath, openNative}) {
  const aliasToken = /^[A-Z]{2,8}-[1-9][0-9]{0,18}$/
  function AliasLookup({read,view,ownsView}) {
    const {selected,generation,epoch}=view.dto
    const [query,setQuery]=useState(''), [frame,setFrame]=useState(null), [status,setStatus]=useState('')
    const current=useRef(null), copySequence=useRef(0)
    const owns = attempt => current.current===attempt&&ownsView(view)
    function reset() {current.current=null;copySequence.current++;setFrame(null);setStatus('')}
    async function lookup(e) {
      e.preventDefault()
      if(!ownsView(view)||!aliasToken.test(query)) return
      reset()
      const attempt={};current.current=attempt
      setStatus('Finding alias…')
      try {
        const path=`${viewPath}&ref=${selected.ref}&generation=${generation}&epoch=${epoch}&alias=${encodeURIComponent(query)}`
        const reply=await read(path,{timeoutMs:10000})
        if(!owns(attempt)) return
        if(reply?.status!==200) {setStatus('Alias lookup unavailable.');return}
        const body=reply.body, match=body?.alias
        if(match?.state==='no-match') {setStatus('No match.');return}
        if(match?.state==='unavailable') {setStatus('Alias lookup unavailable.');return}
        if(body?.ref!==selected.ref||body?.generation!==generation||body?.epoch!==epoch||
           match?.state!=='match'||match.alias!==query||typeof match.native_id!=='string'||
           !match.native_id||/[^A-Za-z0-9._~-]/.test(match.native_id)||match.native_id==='.'||match.native_id==='..'||
           match.link!==`/native/${match.native_id}`) {setStatus('');return}
        setFrame({attempt,match});setStatus('Alias found.')
      } catch {if(owns(attempt)) setStatus('Alias lookup unavailable.')}
    }
    async function copy(result) {
      if(!owns(result.attempt)) return
      const n=++copySequence.current
      let message='Alias copied.'
      try {await navigator.clipboard.writeText(result.match.alias)} catch {message='Clipboard unavailable.'}
      if(n===copySequence.current&&owns(result.attempt)) setStatus(message)
    }
    const result=frame&&owns(frame.attempt)?frame:null
    return el('section',{className:'alias-lookup', 'aria-labelledby':'runway-alias-heading'},
      el('h3',{id:'runway-alias-heading'},'Find a card by alias'),
      el('form',{onSubmit:lookup},el('label',{htmlFor:'runway-card-alias'},'Card alias'),
        div('bar',el('input',{id:'runway-card-alias',type:'text',value:query,maxLength:28,autoComplete:'off',
          spellCheck:false,'aria-describedby':'runway-alias-format',onChange:e=>{reset();setQuery(e.target.value)}}),
        el('button',{type:'submit',disabled:!aliasToken.test(query)},'Find alias')),
        el('p',{id:'runway-alias-format',className:'dim'},'Use the exact alias, for example ABC-123.')),
      result&&div('alias-result',el('p',null,el('strong',null,result.match.alias),` · Card ID: ${result.match.native_id}`),
        el('p',null,el('code',null,result.match.link)),
        div('bar',button('Copy alias',()=>copy(result)),
          // No independent href/default navigation path may bypass the action fence.
          button('Open original',()=>{if(owns(result.attempt)) openNative(result.match.link)}))),
      el('p',{role:'status','data-alias-status':true},ownsView(view)?status:''))
  }
  return AliasLookup
}

const pinnedStats = `
.rw5 .primary{background:#bcea82;color:#18260d;border-color:#bcea82}.rw5 .primary:hover{background:#a5db66}.rw5 .stats{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin:24px 0}
.rw5 .stats button{text-align:left;padding:13px 16px;border-radius:12px}.rw5 .stats .title{display:block;font-weight:650}.rw5 .stats small{display:block}.rw5 .stats strong{font-size:27px;display:block;line-height:1.4;font-variant-numeric:tabular-nums}.rw5 button[aria-pressed=true]{background:var(--accent);border-color:currentColor}
`

const pinnedFields = `
.rw5 textarea{width:100%;display:block;margin-top:5px;font-weight:400;resize:vertical;min-height:96px}.rw5 .empty{padding:24px 0;color:var(--muted-foreground)}
@container(max-width:820px){.rw5 .stats{grid-template-columns:repeat(3,minmax(0,1fr))}}
@container(max-width:620px){.rw5 .stats{grid-template-columns:1fr 1fr;gap:8px}}
`

function createPinnedWorkspace({el, useState, useEffect, useLayoutEffect, useRef, div, button, muted, when, css, navigate}) {
  const freshId = () => crypto.randomUUID().replaceAll('-','')
  // Same whitespace set as Python str.split and the same character rule as intake.acceptable():
  // stable bad categories and noncharacters are hidden; unassigned code points are allowed, so
  // a browser and server on different Unicode versions agree except for newly assigned Cf.
  const SPACE = /[\t\n\v\f\r\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/
  const tidy = text => text.split(SPACE).filter(Boolean).join(' ')
  const hidden = text => /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Zl}\p{Zp}\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]/u.test(text) ||
    [...text].some(c => { const p = c.codePointAt(0); return (p >= 0xfdd0 && p <= 0xfdef) || (p & 0xfffe) === 0xfffe })
  // The host throws httpStatusError: statusCode plus the message "<status>: <body>". Over Electron
  // IPC only the message may survive, so read the status and FastAPI detail from it as a fallback.
  const statusOf = err => err?.statusCode ?? err?.status ?? Number((/\b([45]\d\d): /.exec(String(err?.message||''))||[])[1])
  const refusedOf = err => {
    const body = (/\b400: (\{.*\})$/s.exec(String(err?.message||''))||[])[1]
    try { const m = /^Contains a character Runway can't accept \((U\+[0-9A-F]{4,6})\)$/.exec(JSON.parse(body).detail); return m && m[1] } catch { return null }
  }

  function PinnedWorkspace({ctx,openViews}) {
    const [data,setData] = useState(null), [error,setError] = useState(false)
    const [tab,setTab] = useState('Now'), [form,setForm] = useState(false)
    const [saving,setSaving] = useState(false), [notice,setNotice] = useState('')
    const [draft,setDraft] = useState('')
    const request = useRef(0), retry = useRef(null), sending = useRef(null), navigation = useRef(0)
    const pin = useRef(null), generation = useRef(0), latestRead = useRef(null)
    const main = useRef(null), refreshButton = useRef(null), pageHeading=useRef(null)
    useLayoutEffect(()=>{pageHeading.current?.focus()},[])
    function unavailable() {
      generation.current++
      retry.current=null;sending.current=null;setSaving(false)
      if(main.current?.contains(document.activeElement)&&document.activeElement!==refreshButton.current) {
        refreshButton.current?.focus()
      }
      setData(null);setError(true);setNotice('');setDraft('');setForm(false);setTab('Now')
    }
    function refresh(recovery=null) {
      const n=++request.current
      const read={n,done:readOverview(n,recovery)}
      latestRead.current=read
      return read
    }
    async function readOverview(n,recovery) {
      const started=generation.current, attempt=sending.current
      try {
        const result=await ctx.rest('/overview',{timeoutMs:10000})
        if(started!==generation.current) return
        const latest=n===request.current
        // Only the latest read publishes the view. The active send's own
        // readback and its one awaited follow-up may still prove receipt.
        if(!latest&&!(attempt&&attempt===sending.current&&
           (recovery===attempt||attempt.awaitedRead===n))) return
        // The selected pair comes from the single-pin GET, not the display label or clock.
        // A changed pair is not an authorized switch within this mount.
        const {board,project}=result?.selected||{}
        if(typeof board!=='string'||!board.trim()||typeof project!=='string'||!project.trim()||
           board!==result.board||(pin.current&&(board!==pin.current.board||project!==pin.current.project))||
           !Array.isArray(result.tasks)||!Array.isArray(result.ideas)||
           !Number.isSafeInteger(result.checked)||typeof result.truncated!=='boolean') throw Error()
        if(latest) {
          pin.current ||= {board,project}
          setData(result);setError(false)
        }
        if(attempt?.payload&&attempt===sending.current&&result.ideas.some(i=>
          i?.item===attempt.payload.item&&i.need===attempt.payload.idea)) received(attempt)
      } catch { if(started===generation.current&&n===request.current) unavailable() }
    }
    useEffect(()=>{
      refresh();const timer=setInterval(refresh,30000)
      return ()=>{clearInterval(timer);request.current++;generation.current++;sending.current=null;retry.current=null}
    },[])
    function finishSend(attempt) {
      if(attempt!==sending.current) return
      sending.current=null;setSaving(false)
    }
    function received(attempt) {
      finishSend(attempt)
      retry.current=null;setDraft('');setForm(false)
      if(attempt.navigation===navigation.current) setTab('Ideas')
      setNotice('Received for planning. No work has been approved.')
    }
    async function submit(e) {
      e.preventDefault()
      if(sending.current||error||!data||blocked) return
      const attempt={navigation:navigation.current}
      sending.current=attempt;setSaving(true);setNotice('')
      try {
        retry.current ||= {item:freshId(),idea:tidy(draft)}
        attempt.payload=retry.current
        const result=await ctx.rest('/ideas',{method:'POST',body:attempt.payload,timeoutMs:12000})
        if(attempt!==sending.current) return
        if(!result.key||result.authorized!==false) throw Error()
        received(attempt);await refresh().done
      } catch(err) {
        if(attempt!==sending.current) return
        const status=statusOf(err)
        // A lost reply can still mean the idea was stored; check before asking for anything.
        const read=refresh(attempt)
        await read.done
        if(attempt!==sending.current) return
        // A superseded absence is not final while the newer read can still prove receipt.
        // Wait for at most this one already-started, timed request; later polls cannot extend it.
        const newer=latestRead.current
        if(newer.n>read.n) {
          attempt.awaitedRead=newer.n
          await newer.done
        }
        if(attempt!==sending.current) return
        const point=status===400&&refusedOf(err)
        if(point){retry.current=null;setNotice(`Runway can't accept the character ${point}. Remove it, then send again.`)}
        else if(status===400){retry.current=null;setNotice('Runway rejected this idea. Edit it, then send again.')}
        else if(status===409){retry.current=null;setNotice('The inbox needs reconciliation before new ideas can be saved. Your draft is still here.')}
        else setNotice("Couldn't confirm receipt. Sending again won't create a duplicate.")
      } finally {finishSend(attempt)}
    }
    async function copyId(id) {
      const started=generation.current
      let message='Card ID copied.'
      try { await navigator.clipboard.writeText(id) } catch { message=`Card ID: ${id}` }
      if(started===generation.current) setNotice(message)
    }
    const clean=tidy(draft), size=[...clean].length, unseen=hidden(clean), blocked=!size||size>256||unseen
    const tasks=data?.tasks||[], ideas=data?.ideas||[]
    const active=tasks.filter(t=>t.state!=='done'), held=active.filter(t=>t.state==='blocked'||!t.owner)
    const working=active.filter(t=>t.state==='started'), pending=ideas.filter(i=>i.state==='pending')
    const groups={'Now':active,'Needs review':held,'Started':working,'Ideas':ideas,'History':tasks.filter(t=>t.state==='done')}
    const rows=groups[tab]
    const numbers=[['Now',active.length,'Open tasks'],['Needs review',held.length,'Blocked or unowned'],['Started',working.length,'Worker confirmed'],['Ideas',pending.length,'Awaiting planning'],['History',groups.History.length,'Completed']]
    return div('rw5',el('style',null,css),el('main',{ref:main},
      el('header',{className:'bar'},div('grow',data&&div('label',data.board),el('h1',{ref:pageHeading,tabIndex:-1},'Runway'),data&&muted(`Updated ${when(data.checked)} · Refreshes every 30 seconds`)),
        button('Refresh',()=>refresh(),{ref:refreshButton}),data&&button('Open Kanban',()=>navigate('/kanban')),data&&button('+ Submit idea',()=>{setForm(true);setNotice('')},{className:'primary'}),button('Project views',openViews,{disabled:saving})),
      error&&el('p',{className:'warn',role:'alert'},'View unavailable.'),
      !data&&!error&&muted('Checking view…'),
      data&&el('p',{role:'status'},notice),
      data&&form&&el('form',{onSubmit:submit},el('h2',null,'Send an idea to the planner'),muted('This submits a proposal, not an instruction to start work.'),
        el('label',null,'Your idea',el('textarea',{required:true,rows:4,disabled:saving,value:draft,placeholder:'Describe a problem, a change or anything worth considering',onChange:e=>{retry.current=null;setDraft(e.target.value)}})),
        div('bar',el('button',{className:'primary',type:'submit',disabled:saving||error||blocked},saving?'Sending…':'Send to planner'),button('Close',()=>setForm(false),{disabled:saving}),
          el('span',{className:'dim','aria-live':'polite'},unseen?'Remove hidden characters to send':size>256?`${size}/256 · Shorten to send`:`${size}/256`))),
      data&&div('stats',...numbers.map(([key,n,label])=>button(el('span',null,el('strong',null,n),el('span',{className:'title'},key),el('small',null,label)),()=>{navigation.current++;setTab(key)},{key,title:label,'aria-label':`${key}: ${n}`,'aria-pressed':tab===key}))),
      data?.truncated&&el('p',{className:'warn'},'Partial view: counts cover only the displayed records.'),
      data&&div('panel',el('h2',null,tab==='Now'?'Current work':tab),
        !rows.length&&div('empty',tab==='Ideas'?'No ideas submitted yet.':'Nothing in this view.'),
        ...rows.map(row=>el('div',{className:'row',key:row.id},
          div('grow',el('strong',null,row.title||row.need),muted(tab==='Ideas'?`${when(row.opened)} · ${row.evidence||'Awaiting disposition'}`:`${row.owner||'Unassigned'} · ${row.id}${row.ended?' · '+when(row.ended):''}`)),
          el('span',{className:`badge ${row.state}`},row.state==='claimed'?'Claimed · no bind':row.state),
          tab!=='Ideas'&&button('Copy ID',()=>copyId(row.id))))),
      data&&muted('Started requires a worker bind on the current attempt. A blocked card is not automatically a request for approval.')
    ))
  }
  return PinnedWorkspace
}

const surfaceCss = ({stats='', fields='', aliases=''}) => `
.rw5{height:100%;overflow:auto;color:var(--foreground);container-type:inline-size;font-size:14px;line-height:1.5}
.rw5 *{box-sizing:border-box}.rw5 main{max-width:1100px;margin:auto;padding:30px 28px 60px}
.rw5 h1{font-size:30px;letter-spacing:-1px;line-height:1.2;margin:4px 0 8px}.rw5 h2{font-size:17px;margin:0}.rw5 p{margin:5px 0}
.rw5 .bar,.rw5 .row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.rw5 .grow{flex:1;min-width:0;overflow-wrap:anywhere}
.rw5 .dim,.rw5 small{color:var(--muted-foreground);font-size:12px}.rw5 .label{font-size:11px;font-weight:650;text-transform:uppercase;letter-spacing:1.4px}
.rw5 button,.rw5 textarea,.rw5 input{border:1px solid var(--border);background:transparent;color:inherit;border-radius:8px;padding:8px 12px;font:inherit}.rw5 button{cursor:pointer;font-size:13px;font-weight:550}.rw5 button:disabled{opacity:.5;cursor:default}.rw5 button:hover{background:var(--accent)}.rw5 button:focus-visible{outline:2px solid currentColor}
${stats}.rw5 .panel,.rw5 form{border:1px solid var(--border);border-radius:13px;background:var(--card);margin:16px 0;padding:16px 18px}.rw5 .row{padding:14px 0;border-top:1px solid var(--border)}.rw5 .row:last-child{padding-bottom:2px}.rw5 .panel h2{margin-bottom:12px}
.rw5 .badge{font-size:12px;padding:3px 9px;border-radius:20px;background:var(--accent);white-space:nowrap}.rw5 .blocked,.rw5 .warn{background:rgba(242,159,53,.16)}.rw5 .started,.rw5 .done{background:rgba(88,185,124,.19)}
.rw5 .warn{padding:12px;border-radius:8px}.rw5 label{display:block;margin:12px 0;font-weight:550}
${fields}@container(max-width:620px){.rw5 main{padding:18px 14px}.rw5 header .grow{flex-basis:100%}.rw5 .row .grow{flex-basis:100%}}
.rw5 .views :focus-visible,.rw5 .views h2:focus,.rw5 h1:focus{outline:2px solid currentColor;outline-offset:3px}
.rw5 .views h2{overflow-wrap:anywhere}.rw5 .views button[aria-disabled=true]{cursor:default}
.rw5 .views form{border:0;background:transparent;padding:0;margin:12px 0 16px}
.rw5 .view-choices{min-inline-size:0;border:1px solid var(--border);border-radius:12px;margin:0 0 10px;padding:4px 14px}
.rw5 .view-choices legend{font-weight:650}.rw5 .view-choices label{display:flex;align-items:flex-start;gap:10px;margin:0;padding:9px 0;cursor:pointer}
.rw5 .view-choices input{flex:none;margin:4px 0 0}.rw5 .view-choice{min-width:0;overflow-wrap:anywhere}
.rw5 .view-choice small{display:block}.rw5 .views button[type=submit]{border-color:currentColor}
.rw5 .views{position:relative}.rw5 .view-announcement{position:absolute;inset:0 auto auto 0;width:1px;height:1px;padding:0;margin:0;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
${aliases}.rw5 .joined-fact{border-top:1px solid var(--border);margin-top:12px;padding-top:8px;overflow-wrap:anywhere}
.rw5 .joined-fact h3{font-size:14px;margin:0}.rw5 .joined-fact time{font-variant-numeric:tabular-nums}
`
const when = n => new Date(n*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})
const button = (label,fn,props={}) => el('button',{type:'button',onClick:fn,...props},label)
const div = (className,...children) => el('div',{className},...children)
const muted = text => el('div',{className:'dim'},text)

const viewPath='/overview?selector=1'
const opaque = value => typeof value==='string'&&/^[0-9a-f]{32}$/.test(value)
const choiceOK = c => opaque(c?.ref)&&typeof c.title==='string'&&!!c.title.trim()&&
  (c.mode==='observe-only'||c.mode==='managed')
const modeName = c => c.mode==='observe-only'?'Observe-only':'Managed'
function verifiedView(result,intent) {
  const dto=result?.selector, expires=dto?.lease?.expires_at
  if(dto?.version!==1||dto.complete!==true||!opaque(dto.generation)||!Number.isSafeInteger(expires)||
     !Array.isArray(dto.choices)||!dto.choices.every(choiceOK)) return null
  const expiresAt=expires*1000, remaining=expiresAt-Date.now()
  if(!Number.isSafeInteger(expiresAt)||remaining<=0) return null
  const refs=new Set(dto.choices.map(c=>c.ref)), selected=dto.selected
  if(refs.size!==dto.choices.length||refs.has(dto.generation)) return null
  if(dto.state==='empty') {
    if(refs.size||intent||dto.portfolio_ref!==undefined||selected!==undefined) return null
  } else {
    if(!refs.size||!opaque(dto.portfolio_ref)||refs.has(dto.portfolio_ref)||dto.portfolio_ref===dto.generation) return null
    if(intent&&dto.generation!==intent.generation) return null
    if(dto.state==='portfolio') {
      if(selected!==undefined||(intent&&intent.ref!==dto.portfolio_ref)) return null
    } else if(dto.state==='project') {
      const match=dto.choices.find(c=>c.ref===intent?.ref)
      if(!match||selected?.ref!==match.ref||selected.title!==match.title||selected.mode!==match.mode) return null
    } else return null
  }
  // Wall time rejects late delivery. A monotonic deadline prevents a later wall-clock
  // rollback from lengthening a lease already accepted by this renderer.
  return {dto,expiresAt,deadline:performance.now()+remaining}
}
const remainingLease = view => Math.min(view.expiresAt-Date.now(),view.deadline-performance.now())
function joinedWitness(joined) {
  const witness=joined?.resumed?.witness, pickups=joined?.pickups
  if(joined?.resumed?.state!=='Resumed'||!Array.isArray(pickups)||pickups.length!==1) return null
  const key=witness?.key, other=pickups[0]?.key, at=witness?.occurred_at
  const validKey = parts => Array.isArray(parts)&&parts.length===4&&parts[2]==='pickup'&&
    parts.every(p=>typeof p==='string'&&!!p&&p.trim()===p&&!/[\p{Cc}\p{Cf}]/u.test(p))
  // Compare the whole scoped event key, not the display ID or timestamp alone.
  if(!validKey(key)||!validKey(other)||!key.every((p,i)=>p===other[i])||at!==pickups[0]?.occurred_at||
     typeof at!=='string'||!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(at)) return null
  const date=Date.parse(at)
  return Number.isFinite(date)&&new Date(date).toISOString()===at.replace('Z','.000Z')?witness:null
}
function JoinedFacts({witness}) {
  const at=witness.occurred_at
  return ['Resumed','Confirmed pickup'].map(label=>el('div',{key:label,className:'joined-fact'},
    el('h3',null,label),el('p',null,el('span',null,`Evidence ${witness.key[3]}`),' · ',
      el('time',{dateTime:at},`${at.slice(0,10)} ${at.slice(11,19)} UTC`))))
}
const checking = {state:'checking'}
const unavailable = {state:'unavailable'}
const noActivation = () => null
const noSubscription = () => () => {}

const AliasLookup = createAliasLookup({el, useState, useRef, div, button, viewPath, openNative: path => host.navigate(path)})
const projectCss = surfaceCss({aliases:aliasCss})
const PinnedWorkspace = createPinnedWorkspace({el, useState, useEffect, useLayoutEffect, useRef,
  div, button, muted, when, css:surfaceCss({stats:pinnedStats,fields:pinnedFields}), navigate: path => host.navigate(path)})

function ProjectViews({bridge,activation,profile,preferences,bindGeneration,onLegacy,handoffFocus}) {
  const [frame,setFrame]=useState(activation?checking:unavailable), [draft,setDraft]=useState(null)
  const [announcement,announce]=useState('')
  const current=useRef(null), sequence=useRef(0), active=useRef(false), inFlight=useRef(false)
  const timer=useRef(null), trigger=useRef(null), heading=useRef(null), chooser=useRef(null), focusNeutral=useRef(false)
  const viewRoot=useRef(null), aliasRoot=useRef(null)
  const isCurrentActivation = () => !!activation&&bridge.getActivation()===activation
  const usable = view => isCurrentActivation()&&remainingLease(view)>0
  // Only the disposable owner that pushes earlier alias loss over the existing
  // activation subscription may opt in. A selected reply's epoch is not authority.
  const ownsAliasView = view => bridge?.aliasInvalidation===true&&active.current&&current.current===view&&
    !document.hidden&&usable(view)

  function clearView(next) {
    if(chooser.current?.contains(document.activeElement)||aliasRoot.current?.contains(document.activeElement)) focusNeutral.current=true
    clearTimeout(timer.current);current.current=null
    setDraft(null);announce('');setFrame(next)
  }
  function refuse() {
    sequence.current++;inFlight.current=false
    clearView(unavailable)
    if(!focusNeutral.current&&document.activeElement!==heading.current) announce('View unavailable.')
  }
  function publish(view,announceSelection) {
    function expire() {
      if(current.current!==view) return
      const left=remainingLease(view)
      if(left<=0) refuse()
      else timer.current=setTimeout(expire,Math.min(Math.ceil(left),2147483647))
    }
    if(!usable(view)) return refuse()
    current.current=view
    setFrame({state:view.dto.state,view,sequence:sequence.current})
    const title=view.dto.selected?.title||'Portfolio'
    if(announceSelection) announce(`Showing ${title}.`)
    expire()
  }
  async function read(intent=null,action='refresh') {
    if(!active.current||document.hidden||!isCurrentActivation()) return
    const n=++sequence.current
    inFlight.current=true
    clearView(checking)
    const fresh = () => active.current&&n===sequence.current&&!document.hidden&&isCurrentActivation()
    async function check(target) {
      const query=target?`&ref=${target.ref}&generation=${target.generation}`:''
      // Body-only rest, a browser request claim, and a valid lease are not proof.
      // The disposable transport retains the actual ASGI proof with this reply.
      const reply=await bridge.read(viewPath+query,{timeoutMs:10000})
      if(reply?.status!==200||reply.activation!==activation) return null
      return verifiedView(reply.body,target)
    }
    try {
      let view=await check(intent)
      if(!fresh()) return
      if(!view||!bindGeneration(view.dto.generation)) return refuse()
      if(action==='recall'&&view.dto.state==='portfolio') {
        const saved=preferences.get(profile)
        // A ref is intentionally unmatchable after the issuing generation retires.
        // Never match by display label or authorize from a previous activation.
        if(saved?.generation===view.dto.generation&&view.dto.choices.some(c=>c.ref===saved.ref)) {
          view=await check(saved)
          if(!fresh()) return
          if(!view) return refuse()
        }
      }
      if(!usable(view)) return refuse()
      if(action==='apply') {
        if(view.dto.selected) preferences.set(profile,intent)
        else preferences.delete(profile)
      }
      publish(view,action==='apply'||(action==='recall'&&view.dto.state==='project'))
    } catch { if(fresh()) refuse() }
    finally { if(n===sequence.current) inFlight.current=false }
  }
  function refresh() {
    if(inFlight.current) return
    const view=current.current, dto=view?.dto
    if(view&&!usable(view)) return refuse()
    const ref=dto?.selected?.ref||dto?.portfolio_ref
    read(ref?{ref,generation:dto.generation}:null)
  }
  useLayoutEffect(()=>{
    const root=viewRoot.current
    active.current=true
    if(handoffFocus.current) {handoffFocus.current=false;heading.current?.focus()}
    return ()=>{
      if(root?.contains(document.activeElement)) handoffFocus.current=true
      active.current=false;sequence.current++;clearTimeout(timer.current)
    }
  },[])
  useLayoutEffect(()=>{
    if(focusNeutral.current) {focusNeutral.current=false;heading.current?.focus()}
  },[frame])
  useEffect(()=>{
    if(!activation) return
    read(null,'recall')
    const interval=setInterval(refresh,30000)
    const suspend=()=>{sequence.current++;inFlight.current=false;clearView(checking)}
    const visibility=()=>{if(document.hidden) suspend();else read(null,'recall')}
    const resume=e=>{if(e.persisted) read(null,'recall')}
    document.addEventListener('visibilitychange',visibility)
    window.addEventListener('pagehide',suspend)
    window.addEventListener('pageshow',resume)
    return ()=>{
      clearInterval(interval)
      document.removeEventListener('visibilitychange',visibility)
      window.removeEventListener('pagehide',suspend)
      window.removeEventListener('pageshow',resume)
    }
  },[])

  const invalidated=frame.view&&!usable(frame.view)
  const dto=invalidated?null:frame.view?.dto, state=invalidated?'unavailable':frame.state
  const ready=state==='portfolio'||state==='project', open=ready&&draft!==null
  const selected=dto?.selected, title=selected?.title||({portfolio:'Portfolio',checking:'Checking access…',
    unavailable:'View unavailable',empty:'No projects available'}[state])
  const aliasReady=selected&&Number.isSafeInteger(dto.epoch)&&dto.epoch>0&&ownsAliasView(frame.view)
  // Use only the current selected GET's atomic pair. No cached last positive,
  // legacy rows or alias evidence can fill an absent joined envelope.
  const witness=selected&&frame.view===current.current&&joinedWitness(dto.joined)
  function close() {trigger.current?.focus();setDraft(null)}
  function toggle() {
    const view=current.current
    if(!view) return
    if(!usable(view)) return refuse()
    if(open) return close()
    setDraft(view.dto.selected?.ref||view.dto.portfolio_ref||null)
  }
  function apply(e) {
    e.preventDefault()
    const view=current.current
    if(!view||!usable(view)) return refuse()
    const menu=view.dto
    if(draft!==menu.portfolio_ref&&!menu.choices.some(c=>c.ref===draft)) return refuse()
    close();read({ref:draft,generation:menu.generation},'apply')
  }
  return div('rw5',el('style',null,projectCss),el('main',{className:'views',ref:viewRoot},
    el('h1',null,'Runway'),
    button('Choose a view',toggle,{ref:trigger,'aria-expanded':open,'aria-disabled':!ready,tabIndex:ready?0:-1,
      'aria-controls':open?'runway-view-chooser':undefined}),
    el('form',open?{id:'runway-view-chooser',ref:chooser,onSubmit:apply,onKeyDown:e=>{
      if(e.key==='Escape'){e.stopPropagation();close()}
    }}:{hidden:true},open&&el('fieldset',{className:'view-choices'},el('legend',null,'Show'),
      ...[{ref:dto.portfolio_ref,title:'Portfolio'},...dto.choices].map(c=>el('label',{key:c.ref},
        el('input',{type:'radio',name:'runway-view',checked:draft===c.ref,onChange:()=>setDraft(c.ref)}),
        el('span',{className:'view-choice'},c.title,c.mode&&el('small',null,modeName(c)))))),
      open&&div('bar',el('button',{type:'submit'},'Apply view'),button('Cancel',close))),
    div('panel',el('h2',{tabIndex:-1,ref:heading},title),
      state==='unavailable'&&el('p',null,'We can’t verify this view right now.'),
      state==='empty'&&el('p',null,'No enrolled projects are readable in this profile.'),
      state==='portfolio'&&el('p',null,'Choose an enrolled project to see its verified view.'),
      selected&&el('p',null,(aliasReady||witness)?modeName(selected):`${modeName(selected)} · Project details aren’t available in this view.`),
      witness&&el(JoinedFacts,{witness}),
      aliasReady&&el('div',{ref:aliasRoot},el(AliasLookup,{key:frame.sequence,read:(path,opts)=>bridge.read(path,opts),view:frame.view,ownsView:ownsAliasView}))),
    el('p',{role:'status',className:'view-announcement'},invalidated?'':announcement),
    // Explicitly enter the separately verified, original pin. Never use it as
    // selector fallback, and never pass a selector ref into its reads or writes.
    div('bar',button('Check again',refresh,{disabled:!activation}),button('Open pinned workspace',onLegacy,{'aria-describedby':'runway-pin-note'})),
    el('p',{className:'dim',id:'runway-pin-note'},'The pinned workspace is separate from this view.')
  ))
}

function RunwaySurface({ctx,bridge,activation,profile,preferences,generations,handoffFocus}) {
  const [legacy,setLegacy]=useState(false), surface=useRef(null)
  const [mount]=useState(()=>Symbol())
  function bindGeneration(generation) {
    // A known generation cannot move between mounts or activations. This is
    // an extra refusal, not a substitute for the reply's activation proof.
    const prior=generations.get(generation)
    if(prior&&(prior.mount!==mount||prior.activation!==activation)) return false
    if(!prior) generations.set(generation,{mount,activation})
    return true
  }
  useLayoutEffect(()=>()=>{
    handoffFocus.current=!!surface.current?.contains(document.activeElement)
  },[])
  return el('div',{ref:surface,style:{height:'100%'}},legacy
    ?el(PinnedWorkspace,{ctx,openViews:()=>{handoffFocus.current=true;setLegacy(false)}})
    // Only the chooser remounts on activation-only changes. The separately
    // pinned workspace keeps its own profile boundary and in-flight receipt.
    :el(ProjectViews,{key:activation??'unavailable',bridge,activation,profile,preferences,bindGeneration,
      handoffFocus,onLegacy:()=>setLegacy(true)}))
}
export default {
  id:'staff-runway',name:'Runway',
  register(ctx){
    // Optional, offline-only seam. No live SDK/provider is assumed or wired.
    const candidate=ctx.runwaySelector
    const bridge=typeof candidate?.getActivation==='function'&&typeof candidate.subscribe==='function'&&
      typeof candidate.read==='function'?candidate:null
    function Workspace(){
      const profile=useValue(host.state.profile), preferences=useRef(new Map()), generations=useRef(new Map())
      const handoffFocus=useRef(false)
      const stamp=useSyncExternalStore(bridge?.subscribe??noSubscription,bridge?.getActivation??noActivation)
      const activation=opaque(stamp)?stamp:null
      return el(RunwaySurface,{ctx,bridge,activation,key:profile,profile,
        preferences:preferences.current,generations:generations.current,handoffFocus})
    }
    ctx.register({id:'workspace',area:ROUTES_AREA,data:{path:'/runway'},render:()=>el(Workspace)})
    ctx.register({id:'navigation',area:SIDEBAR_NAV_AREA,data:{path:'/runway',label:'Runway',codicon:'rocket'}})
  }
}
