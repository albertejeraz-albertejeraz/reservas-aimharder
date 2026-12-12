# Reservas automáticas AimHarder · Thunderbox

Reserva solo, en el segundo en que se abre la reserva (5 días antes de la clase):

- **Todas las HYBRID de tarde** (desde las 14:00). Las de mañana no.
- **ENDURANCE del jueves** que empieza entre las 20:00 y las 20:45 (en el horario actual es a las 20:15).

Funciona en GitHub Actions, así que no hace falta tener el ordenador encendido.

## Puesta en marcha (unos 10 minutos)

1. Crea una cuenta en [github.com](https://github.com) si no tienes, y un **repositorio nuevo privado** (por ejemplo, `reservas-aimharder`).
2. Sube estos archivos al repositorio respetando las carpetas, incluida `.github/workflows/reservas.yml`. Lo más fácil es arrastrarlos desde el ordenador en *Add file → Upload files*.
3. En el repositorio, ve a **Settings → Secrets and variables → Actions → New repository secret** y crea dos secretos:
   - `AIMHARDER_EMAIL`: el email con el que entras en AimHarder.
   - `AIMHARDER_PASSWORD`: tu contraseña de AimHarder.
4. Prueba que funciona: **Actions → Reservas AimHarder → Run workflow**, con "Solo probar" marcado. En el registro tiene que aparecer `Sesión iniciada` y la lista de clases que reservaría. En esta prueba no se reserva nada.
5. Listo. A partir de ahí se ejecuta solo cada 15 minutos por la tarde.

## Notificación al móvil (ntfy)

1. Instala la app **ntfy** (gratis, para Android e iPhone).
2. En la app, pulsa **+** y suscríbete a un tema con un nombre difícil de adivinar, por ejemplo `alberto-thunderbox-8k3q9z`. Cualquiera que sepa el nombre puede leer los avisos, así que no uses uno sencillo.
3. Crea el secreto `NTFY_TOPIC` en GitHub con ese mismo nombre.

Te llegará un aviso con ✅ por cada clase reservada y otro con ❌ si alguna falla.

## Evento en Google Calendar (albertotejerahaz@gmail.com)

1. Abre [script.google.com](https://script.google.com) con esa cuenta y crea un **Nuevo proyecto**.
2. Pega el contenido de `google-apps-script.gs` y cambia `TOKEN` por una clave larga que te inventes.
3. **Implementar → Nueva implementación → Aplicación web**. En "Ejecutar como" elige *Yo* y en "Quién tiene acceso" elige *Cualquier usuario*. Autoriza los permisos y copia la URL que termina en `/exec`.
4. Crea dos secretos en GitHub:
   - `CALENDAR_WEBHOOK_URL`: la URL `/exec` que has copiado.
   - `CALENDAR_WEBHOOK_TOKEN`: la misma clave que pusiste en `TOKEN`.

Cada reserva aparecerá en tu calendario principal como "Hybrid · Thunderbox" (o "Endurance · Thunderbox"), en amarillo, con la dirección del box y un recordatorio 1 hora antes. Si la misma clase llega dos veces, no se duplica.

**Probar los avisos:** *Run workflow* con "Solo probar" y "Enviar una notificación y un evento de prueba" marcados. Te llegará un push y se creará el evento "Prueba · Thunderbox" dentro de una hora, que luego puedes borrar.

Las notificaciones y el calendario son opcionales: si no configuras esos secretos, el script sigue reservando igual.

## Cómo funciona

- Cada ejecución inicia sesión y revisa las clases de hoy y de los próximos 5 días.
- Si una clase de la lista abrió hace menos de 2 horas y no estás apuntado (por ejemplo, porque GitHub se retrasó), la reserva en ese momento.
- Si a una clase se le abre la reserva en los próximos 15 minutos (así solo una ejecución espera cada apertura), espera hasta ese segundo y lo intenta durante 2 minutos seguidos.
- Hay dos ejecuciones que cubren cada apertura, por si GitHub se retrasa con una.
- Si falla una reserva en la apertura (por ejemplo, porque no te quedan créditos), la ejecución sale en rojo y GitHub te manda un email.

## Cambiar qué clases reserva

Edita `config.json`. En `dias`, 0 es el lunes y 6 el domingo. `desde` y `hasta` marcan el rango de la **hora de inicio** de la clase. El nombre tiene que coincidir exactamente con el de AimHarder: `ENDURANCE` no incluye "FUNCIONAL / ENDURANCE".

Si añades clases que abren antes de las 15:00 o después de las 22:00, amplía también las horas del `cron` en `.github/workflows/reservas.yml` (están en hora UTC).

## Para que no te pille por sorpresa

- Usa la API interna de la web de AimHarder, que no es oficial. Si AimHarder la cambia, el script dejará de funcionar y lo verás en rojo en Actions.
- Si cancelas una clase en AimHarder, el evento no se borra solo del calendario; bórralo tú.
- Si un día no vas a ir, cancela la reserva desde la app como siempre. El script no la vuelve a reservar (solo recupera clases que abrieron hace menos de 2 horas). Si te vas de vacaciones, desactívalo en *Actions → ⋯ → Disable workflow*.
- Con un repositorio privado se gastan unos 1.500 de los 2.000 minutos gratis al mes de GitHub Actions. Si el repositorio es público, los minutos son ilimitados y tus credenciales siguen protegidas en los Secrets.
