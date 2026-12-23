import { host, useValue, ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'
import { createElement as el, useState, useEffect, useRef } from 'react'

const css = `
.rw5{height:100%;overflow:auto;color:var(--foreground);container-type:inline-size;font-size:14px;line-height:1.5}
.rw5 *{box-sizing:border-box}.rw5 main{max-width:1100px;margin:auto;padding:30px 28px 60px}
.rw5 h1{font-size:30px;letter-spacing:-1px;line-height:1.2;margin:4px 0 8px}.rw5 h2{font-size:17px;margin:0}.rw5 p{margin:5px 0}
.rw5 .bar,.rw5 .row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.rw5 .grow{flex:1;min-width:0;overflow-wrap:anywhere}
.rw5 .dim,.rw5 small{color:var(--muted-foreground);font-size:12px}.rw5 .label{font-size:11px;font-weight:650;text-transform:uppercase;letter-spacing:1.4px}
.rw5 button,.rw5 textarea,.rw5 input{border:1px solid var(--border);background:transparent;color:inherit;border-radius:8px;padding:8px 12px;font:inherit}.rw5 button{cursor:pointer;font-size:13px;font-weight:550}.rw5 button:disabled{opacity:.5;cursor:default}.rw5 button:hover{background:var(--accent)}.rw5 button:focus-visible{outline:2px solid currentColor}
.rw5 .primary{background:#bcea82;color:#18260d;border-color:#bcea82}.rw5 .primary:hover{background:#a5db66}.rw5 .stats{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin:24px 0}
.rw5 .stats button{text-align:left;padding:13px 16px;border-radius:12px}.rw5 .stats .title{display:block;font-weight:650}.rw5 .stats small{display:block}.rw5 .stats strong{font-size:27px;display:block;line-height:1.4;font-variant-numeric:tabular-nums}.rw5 button[aria-pressed=true]{background:var(--accent);border-color:currentColor}
.rw5 .panel,.rw5 form{border:1px solid var(--border);border-radius:13px;background:var(--card);margin:16px 0;padding:16px 18px}.rw5 .row{padding:14px 0;border-top:1px solid var(--border)}.rw5 .row:last-child{padding-bottom:2px}.rw5 .panel h2{margin-bottom:12px}
.rw5 .badge{font-size:12px;padding:3px 9px;border-radius:20px;background:var(--accent);white-space:nowrap}.rw5 .blocked,.rw5 .warn{background:rgba(242,159,53,.16)}.rw5 .started,.rw5 .done{background:rgba(88,185,124,.19)}
.rw5 .warn{padding:12px;border-radius:8px}.rw5 label{display:block;margin:12px 0;font-weight:550}.rw5 textarea{width:100%;display:block;margin-top:5px;font-weight:400;resize:vertical;min-height:96px}.rw5 .empty{padding:24px 0;color:var(--muted-foreground)}
@container(max-width:820px){.rw5 .stats{grid-template-columns:repeat(3,minmax(0,1fr))}}
@container(max-width:620px){.rw5 main{padding:18px 14px}.rw5 .stats{grid-template-columns:1fr 1fr;gap:8px}.rw5 header .grow{flex-basis:100%}.rw5 .row .grow{flex-basis:100%}}
`
const when = n => new Date(n*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})
const button = (label,fn,props={}) => el('button',{type:'button',onClick:fn,...props},label)
const div = (className,...children) => el('div',{className},...children)
const muted = text => el('div',{className:'dim'},text)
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

function Page({ctx}) {
  const [data,setData] = useState(null), [error,setError] = useState(false)
  const [tab,setTab] = useState('Now'), [form,setForm] = useState(false)
  const [saving,setSaving] = useState(false), [notice,setNotice] = useState('')
  const [draft,setDraft] = useState('')
  const request = useRef(0), retry = useRef(null), sending = useRef(false)
  async function refresh() {
    const n=++request.current
    try {
      const result=await ctx.rest('/overview',{timeoutMs:10000})
      if(n!==request.current) return
      if(!Array.isArray(result.tasks)||!Array.isArray(result.ideas)) throw Error()
      setData(result); setError(false)
    } catch { if(n===request.current) setError(true) }
  }
  useEffect(()=>{refresh();const timer=setInterval(refresh,30000);return ()=>{clearInterval(timer); request.current++}},[])
  function received() {
    retry.current=null;setDraft('');setForm(false);setTab('Ideas')
    setNotice('Received for planning. No work has been approved.')
  }
  async function submit(e) {
    e.preventDefault()
    if(sending.current||error||!data||blocked) return
    sending.current=true;setSaving(true);setNotice('')
    try {
      if(!retry.current) retry.current={item:freshId(),idea:tidy(draft)}
      const result=await ctx.rest('/ideas',{method:'POST',body:retry.current,timeoutMs:12000})
      if(!result.key||result.authorized!==false) throw Error()
      received();await refresh()
    } catch(err) {
      const status=statusOf(err)
      // A lost reply can still mean the idea was stored; check before asking for anything.
      let stored=false
      try {
        const latest=await ctx.rest('/overview',{timeoutMs:10000})
        stored=Array.isArray(latest.ideas)&&latest.ideas.some(i=>i.item===retry.current?.item)
        if(stored){received();setData(latest);setError(false)}
      } catch {}
      const point=status===400&&refusedOf(err)
      if(!stored&&point){retry.current=null;setNotice(`Runway can't accept the character ${point}. Remove it, then send again.`)}
      else if(!stored&&status===400){retry.current=null;setNotice('Runway rejected this idea. Edit it, then send again.')}
      else if(!stored&&status===409){retry.current=null;setNotice('The inbox needs reconciliation before new ideas can be saved. Your draft is still here.')}
      else if(!stored) setNotice("Couldn't confirm receipt. Sending again won't create a duplicate.")
    } finally {sending.current=false;setSaving(false)}
  }
  const clean=tidy(draft), size=[...clean].length, unseen=hidden(clean), blocked=!size||size>256||unseen
  const tasks=data?.tasks||[], ideas=data?.ideas||[]
  const active=tasks.filter(t=>t.state!=='done'), held=active.filter(t=>t.state==='blocked'||!t.owner)
  const working=active.filter(t=>t.state==='started'), pending=ideas.filter(i=>i.state==='pending')
  const groups={'Now':active,'Needs review':held,'Started':working,'Ideas':ideas,'History':tasks.filter(t=>t.state==='done')}
  const rows=groups[tab]
  const numbers=[['Now',active.length,'Open tasks'],['Needs review',held.length,'Blocked or unowned'],['Started',working.length,'Worker confirmed'],['Ideas',pending.length,'Awaiting planning'],['History',groups.History.length,'Completed']]
  return div('rw5',el('style',null,css),el('main',null,
    el('header',{className:'bar'},div('grow',div('label',data?.board||'Project delivery'),el('h1',null,'Runway'),muted(data?`Updated ${when(data.checked)} · Refreshes every 30 seconds`:'Waiting for coordinator')),
      button('Refresh',refresh),button('Open Kanban',()=>host.navigate('/kanban')),button('+ Submit idea',()=>{setForm(true);setNotice('')},{className:'primary',disabled:!data||error})),
    error&&el('p',{className:'warn',role:'alert'},data?'Connection lost. Showing the last snapshot. Submission paused.':'No coordinator data. Check the enabled plugin and private project setup.'),
    el('p',{role:'status'},notice),
    form&&el('form',{onSubmit:submit},el('h2',null,'Send an idea to the planner'),muted('This submits a proposal, not an instruction to start work.'),
      el('label',null,'Your idea',el('textarea',{required:true,rows:4,disabled:saving,value:draft,placeholder:'Describe a problem, a change or anything worth considering',onChange:e=>{retry.current=null;setDraft(e.target.value)}})),
      div('bar',el('button',{className:'primary',type:'submit',disabled:saving||error||blocked},saving?'Sending…':'Send to planner'),button('Close',()=>setForm(false),{disabled:saving}),
        el('span',{className:'dim','aria-live':'polite'},unseen?'Remove hidden characters to send':size>256?`${size}/256 · Shorten to send`:`${size}/256`))),
    data&&div('stats',...numbers.map(([key,n,label])=>button(el('span',null,el('strong',null,n),el('span',{className:'title'},key),el('small',null,label)),()=>setTab(key),{key,title:label,'aria-label':`${key}: ${n}`,'aria-pressed':tab===key}))),
    data?.truncated&&el('p',{className:'warn'},'Partial view: counts cover only the displayed records.'),
    data&&div('panel',el('h2',null,tab==='Now'?'Current work':tab),
      !rows.length&&div('empty',tab==='Ideas'?'No ideas submitted yet.':'Nothing in this view.'),
      ...rows.map(row=>el('div',{className:'row',key:row.id},
        div('grow',el('strong',null,row.title||row.need),muted(tab==='Ideas'?`${when(row.opened)} · ${row.evidence||'Awaiting disposition'}`:`${row.owner||'Unassigned'} · ${row.id}${row.ended?' · '+when(row.ended):''}`)),
        el('span',{className:`badge ${row.state}`},row.state==='claimed'?'Claimed · no bind':row.state),
        tab!=='Ideas'&&button('Copy ID',async()=>{try{await navigator.clipboard.writeText(row.id);setNotice('Card ID copied.')}catch{setNotice(`Card ID: ${row.id}`)}})))),
    data&&muted('Started requires a worker bind on the current attempt. A blocked card is not automatically a request for approval.')
  ))
}
export default {
  id:'staff-runway',name:'Runway',
  register(ctx){
    function Workspace(){const profile=useValue(host.state.profile);return el(Page,{ctx,key:profile})}
    ctx.register({id:'workspace',area:ROUTES_AREA,data:{path:'/runway'},render:()=>el(Workspace)})
    ctx.register({id:'navigation',area:SIDEBAR_NAV_AREA,data:{path:'/runway',label:'Runway',codicon:'rocket'}})
  }
}
