// Minimal Editorial helper: moves engineering disclaimers and boundary notes
// out of permanent body copy into an accessible hover/focus tooltip.
export function InfoTip({text,label='查看说明'}:{text:string;label?:string}){
 return <span className="m-infotip">
  <button type="button" className="m-infotip-btn" aria-label={label} title={text}>i</button>
  <span className="m-infotip-pop" role="tooltip">{text}</span>
 </span>;
}
