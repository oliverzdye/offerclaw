export function Brand({ subtitle = false }: { subtitle?: boolean }) {
  return <div className="autofinder-brand">
    <img width="36" height="36" alt="" src={import.meta.env.BASE_URL + 'favicon.svg'}/>
    <div><strong>AutoFinder</strong>{subtitle && <small>日常工作台</small>}</div>
  </div>
}
