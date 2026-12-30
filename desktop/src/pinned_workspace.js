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
