/**
 * Recibe las reservas del script de GitHub y crea el evento en tu Google Calendar.
 *
 * 1. Entra en https://script.google.com con albertotejerahaz@gmail.com → Nuevo proyecto.
 * 2. Borra lo que haya y pega este archivo entero.
 * 3. Cambia TOKEN por una contraseña larga inventada (la misma que pondrás en el secreto CALENDAR_WEBHOOK_TOKEN).
 * 4. Implementar → Nueva implementación → tipo "Aplicación web":
 *      - Ejecutar como: Yo
 *      - Quién tiene acceso: Cualquier usuario
 *    Autoriza los permisos de Calendar y copia la URL que termina en /exec.
 */

const TOKEN = 'CAMBIA-ESTO-POR-UNA-CLAVE-LARGA';
const AVISO_MINUTOS_ANTES = 60; // recordatorio en el móvil antes de la clase

function doPost(e) {
  let d;
  try {
    d = JSON.parse(e.postData.contents);
  } catch (err) {
    return respuesta('error: json');
  }
  if (d.token !== TOKEN) return respuesta('error: token');

  const cal = CalendarApp.getDefaultCalendar();
  const inicio = new Date(d.inicio);
  const fin = new Date(d.fin);

  // Evita duplicados si la misma clase llega dos veces
  const yaExiste = cal.getEvents(inicio, fin).some(function (ev) {
    return ev.getTag('aimharder_id') === String(d.id);
  });
  if (yaExiste) return respuesta('ok: ya estaba en el calendario');

  const ev = cal.createEvent(d.titulo, inicio, fin, {
    location: d.lugar || '',
    description: d.descripcion || '',
  });
  ev.setTag('aimharder_id', String(d.id));
  ev.removeAllReminders();
  ev.addPopupReminder(AVISO_MINUTOS_ANTES);
  ev.setColor(CalendarApp.EventColor.YELLOW);
  return respuesta('ok: evento creado');
}

function respuesta(txt) {
  return ContentService.createTextOutput(txt);
}
