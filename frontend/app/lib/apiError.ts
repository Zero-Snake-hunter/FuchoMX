// Convierte los errores de la API en texto legible para el usuario.
//
// FastAPI manda `detail` como string en los errores normales (HTTPException),
// pero en los de validación (422) lo manda como una lista de objetos
// `{ loc, msg, type }`. Mostrar esa lista tal cual produce "[object Object]".

const FIELD_MESSAGES: Record<string, string> = {
  display_name: 'El nombre debe tener entre 3 y 20 caracteres.',
  email: 'Ingresa un correo válido.',
  password: 'La contraseña debe tener entre 6 y 72 caracteres.',
  new_password: 'La contraseña debe tener entre 6 y 72 caracteres.',
};

const GENERIC_VALIDATION_MESSAGE = 'Revisa los datos e inténtalo de nuevo.';

type ValidationItem = { loc?: (string | number)[] };

/** Texto legible para un `detail` de FastAPI, o null si no hay detail usable. */
export function describeApiDetail(detail: unknown): string | null {
  if (typeof detail === 'string') return detail;
  if (!Array.isArray(detail)) return null;

  const messages: string[] = [];
  for (const item of detail as ValidationItem[]) {
    const loc = item?.loc;
    const field = Array.isArray(loc) ? loc[loc.length - 1] : undefined;
    const text = (typeof field === 'string' && FIELD_MESSAGES[field]) || GENERIC_VALIDATION_MESSAGE;
    if (!messages.includes(text)) messages.push(text);
  }
  return messages.length > 0 ? messages.join('\n') : GENERIC_VALIDATION_MESSAGE;
}

/** Mensaje para mostrar a partir de un error de axios, con `fallback` si no hay nada mejor. */
export function getApiErrorMessage(error: any, fallback: string): string {
  const detail = describeApiDetail(error?.response?.data?.detail);
  if (detail) return detail;
  if (error?.message === 'Network Error') return 'Error de conexión. Verifica tu internet.';
  if (error?.code === 'ECONNABORTED') return 'Tiempo de espera agotado. Intenta de nuevo.';
  return fallback;
}
