export function downloadCsv(filename:string, headers:string[], rows:(string|number|null|undefined)[][]){
  const escape=(value:unknown)=>`"${String(value??'').replaceAll('"','""')}"`;
  const csv='\ufeff'+[headers,...rows].map(row=>row.map(escape).join(';')).join('\r\n');
  const blob=new Blob([csv],{type:'text/csv;charset=utf-8;'});
  const url=URL.createObjectURL(blob);
  const link=document.createElement('a');
  link.href=url; link.download=filename; document.body.appendChild(link); link.click(); link.remove();
  URL.revokeObjectURL(url);
}
