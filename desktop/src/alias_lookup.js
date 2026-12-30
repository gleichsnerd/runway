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
