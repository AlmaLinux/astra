// For pages whose name only arrives with their data; the form matches base.html's <title>.
export function setPageTitle(name: string): void {
  document.title = `${name} - Astra`;
}
