export function element(tag,text,className){
  const node=document.createElement(tag);
  if(text!==undefined)node.textContent=text;
  if(className)node.className=className;
  return node;
}

export function ApprovalCard({title,content=[],actions=[],docked=false,composer=false}){
  const card=element('section',undefined,docked?'card choice-panel question-card':'card');
  const heading=element('h2',title);
  if(docked){
    heading.id='clarification-title';
    card.setAttribute('aria-labelledby',heading.id);
  }
  card.append(heading);
  if(docked){
    const body=element('div',undefined,'clarification-body');
    body.append(...content.filter(Boolean));card.append(body);
    if(composer)card.append(element('div',undefined,'clarification-composer'));
  }else card.append(...content.filter(Boolean));
  if(actions.some(Boolean)){
    const footer=element('div',undefined,'actions');
    footer.append(...actions.filter(Boolean));card.append(footer);
  }
  return card;
}

export function SelectionCard({title,options,selected,onSelect,onConfirm,onDecide,onError,note,commands=[],
                              disabled=false,docked=true,composer=false,style='rows'}){
  const choices=element('div',undefined,'input-choices choice-'+style);
  choices.setAttribute('role','group');choices.setAttribute('aria-label',title);
  const confirm=element('button','下一步','primary');
  confirm.type='button';
  const rows=options.map(option=>{
    const button=element('button',undefined,'input-choice-button');
    button.type='button';button.disabled=disabled;
    button.setAttribute('aria-label',option.label);
    button.append(...[option.preview,element('strong',option.label),option.detail&&element('small',option.detail)].filter(Boolean));
    button.onclick=()=>{selected=option.value;onSelect?.(selected);update();};
    if(option.trailing){
      const row=element('div',undefined,'voice-option');
      button.classList.add('voice-option-choice');
      row.append(button,option.trailing);choices.append(row);
    }else choices.append(button);
    return button;
  });
  function update(){
    rows.forEach((button,index)=>button.setAttribute('aria-pressed',String(options[index].value===selected)));
    confirm.disabled=disabled||!options.some(option=>option.value===selected);
  }
  confirm.onclick=()=>Promise.resolve().then(()=>{
    const option=options.find(item=>item.value===selected);
    if(option)return onConfirm(option);
  }).catch(onError);
  update();
  const decide=onDecide?element('button','让 AI 决定','choice-assist'):null;
  if(decide){
    decide.type='button';decide.disabled=disabled;
    decide.onclick=()=>Promise.resolve().then(onDecide).catch(onError);
  }
  return ApprovalCard({title,content:[note,choices],actions:[decide,...commands,confirm],docked,composer});
}

export function DynamicForm({title,fields,values,onSubmit,onError,submitLabel='确认',disabled=false}){
  const form=element('form',undefined,'generated-form');
  for(const field of fields){
    const control=element(field.type||'input');
    control.name=field.name;
    if(field.type==='select'){
      for(const option of field.options)control.append(new Option(option.label,option.value));
    }
    if(field.type==='textarea')control.rows=field.rows||3;
    if(field.maxLength)control.maxLength=field.maxLength;
    if(field.placeholder)control.placeholder=field.placeholder;
    control.required=!!field.required;
    control.disabled=disabled;
    control.value=values[field.name]??field.initial??'';
    control.oninput=()=>{values[field.name]=control.value;};
    const label=element('label');
    label.append(element('span',field.label),control);form.append(label);
  }
  const submit=element('button',submitLabel,'primary');
  submit.type='submit';submit.disabled=disabled;
  form.append(submit);
  form.onsubmit=event=>{
    event.preventDefault();
    if(disabled)return;
    Promise.resolve().then(()=>onSubmit(Object.fromEntries(new FormData(form)))).catch(onError);
  };
  return ApprovalCard({title,content:[form]});
}

export function AudioPlayer({src,label='配音试听'}){
  const player=element('audio');
  player.controls=true;player.preload='metadata';player.src=src;
  player.setAttribute('aria-label',label);
  return player;
}

export function VideoPreview({src,poster,ratio,preload='metadata'}){
  const player=element('video');
  player.controls=true;player.preload=preload;player.src=src;
  if(poster)player.poster=poster;
  if(ratio)player.style.aspectRatio=ratio==='9:16'?'9 / 16':'16 / 9';
  return player;
}

export function ProgressBar(card,{label,status='running',value=0,total=0,badge='',error=''}){
  const signature=JSON.stringify([label,status,value,total,badge,error]);
  if(card.dataset.signature===signature)return;
  if(status==='running'&&card.dataset.status!=='running')card.replaceChildren();
  card.dataset.signature=signature;
  card.dataset.status=status;
  card.hidden=false;
  if(!card.firstElementChild){
    const heading=element('div',undefined,'task-progress-heading'), title=element('strong');
    title.setAttribute('role','status');
    heading.append(title,element('small'));
    const track=element('div',undefined,'task-meter');
    track.setAttribute('role','progressbar');
    card.append(heading,track,element('p',undefined,'task-progress-error'));
  }
  const [heading,track,note]=card.children;
  const [title,amount]=heading.children;
  if(title.textContent!==label)title.textContent=label;
  amount.hidden=!badge;amount.textContent=badge;
  note.hidden=!error;note.textContent=error;
  track.hidden=status==='failed'||status==='waiting';
  const previous=Number(track.style.getPropertyValue('--progress'));
  const shown=status==='done'?1:total>0?Math.max(previous,Math.min(1,value/total)):previous;
  track.style.setProperty('--progress',String(shown));
  track.classList.toggle('indeterminate',status==='running'&&total===0);
  track.setAttribute('aria-label',label);
  if(total>0){
    track.setAttribute('aria-valuemin','0');
    track.setAttribute('aria-valuemax',String(total));
    track.setAttribute('aria-valuenow',String(value));
  }else for(const name of ['aria-valuemin','aria-valuemax','aria-valuenow'])track.removeAttribute(name);
}
