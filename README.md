# Remote Radio Galvarino

![Licencia MIT](https://img.shields.io/badge/Licencia-MIT-green.svg)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)
![Red Local LAN](https://img.shields.io/badge/Red-IP%20Interna%20LAN-ef443b.svg)

Aplicación de escritorio de acceso remoto **estilo AnyDesk**, **gratuita y de código abierto (Licencia MIT)**, diseñada para operar en **red local (IP interna)** con **imagen en tiempo real, audio del sistema en vivo, transferencia de archivos de doble panel y contraseña rotativa automática**.

## Características principales

- **Interfaz nativa Todo-en-Uno (estilo AnyDesk):** Un solo programa actúa como **servidor** ("Este puesto de trabajo") y como **cliente** ("Otro puesto de trabajo") con pestañas de sesión.
- **Conexión por IP interna (LAN):** Muestra tu IP interna y puerto en grande (ej. `192.168.1.45:8765`) sin servidores externos ni cuentas.
- **Contraseña rotativa automática:** Genera códigos seguros (`XXXX-XXXX`) que cambian automáticamente cada 60 s, 2 min o 5 min, con rotación manual y bloqueo temporal tras 5 intentos fallidos.
- **Imagen y control remoto:** Pantalla en tiempo real dentro de una pestaña dedicada con control completo de ratón, scroll y teclado.
- **Audio en vivo:** Captura el audio del sistema en Windows mediante WASAPI Loopback (`pyaudiowpatch`) o `sounddevice` y lo reproduce directamente en el PC cliente.
- **Transferencia de archivos de doble panel:** Ventana tipo AnyDesk (*Este equipo* a la izquierda vs *Equipo remoto* a la derecha) con botones **Subir ->** y **<- Descargar**.
- **Sesiones recientes:** Guarda tus equipos frecuentes de la red interna para reconectar en segundos.

## Instalación y uso rápido (Windows)

1. Descarga o clona este repositorio en ambos equipos de tu red interna.
2. Haz doble clic en **`iniciar_windows.bat`** (la primera vez creará `.venv` e instalará las dependencias).
3. Permite el acceso en **Redes privadas** cuando aparezca el Firewall de Windows.
4. En el equipo que quieres controlar, mira su **IP interna** y su **Contraseña rotativa** en la tarjeta **"Este puesto de trabajo"**.
5. En tu otro PC, ingresa esos datos en la barra superior **"Otro puesto (IP interna)"** y pulsa **Conectar**.

## Subir a GitHub

1. Crea un repositorio vacío en [github.com/new](https://github.com/new) (sin README ni LICENSE).
2. Ejecuta **`subir_a_github.bat`** y pega la URL de tu repositorio.
