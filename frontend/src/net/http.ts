/** Show the server's explanation without losing non-JSON HTTP errors. */
export async function readJson<T>(response: Response): Promise<T> {
  if (response.headers.get('content-type')?.startsWith('text/html')) {
    throw new Error(`The API returned a web page (${response.status}). Check the server address and reload.`)
  }
  if (!response.ok) {
    const text = await response.text()
    let message = text
    try {
      const { detail } = JSON.parse(text)
      if (detail != null) message = typeof detail === 'string' ? detail : JSON.stringify(detail)
    } catch {
      // Plain-text responses have no FastAPI detail field.
    }
    throw new Error(message || `Request failed (${response.status})`)
  }
  return response.json() as Promise<T>
}
