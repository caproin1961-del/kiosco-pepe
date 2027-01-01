# PEPE Kiosco · ERP + ARM (SaaS)

Sistema de gestión para kioscos y comercios de alimentos. Une el punto de venta de la PC, el celular como escáner, un panel web en la nube y un bot de WhatsApp.

- **ERP:** ventas, stock, compras, proveedores, caja y pedidos.
- **ARM (cuentas a cobrar):** cuenta corriente y fiado de clientes, vencimientos y cobranzas.
- **SaaS:** acceso web desde PC, notebook o celular, con evolución prevista a varios comercios y sucursales.

> Proyecto personal de aprendizaje, en desarrollo.

## Módulos

| Módulo | Función |
|---|---|
| Vender | Venta por categoría o código, carrito y cobro |
| Stock | Catálogo, existencias, mínimos y kardex |
| Compras | Ingreso de mercadería y actualización de stock |
| Proveedores | Datos, reposición y pedidos por WhatsApp |
| Caja | Movimientos y registro de cobros |
| Clientes | Cuenta corriente y fiado |
| Catálogo y pedidos | Catálogo en línea y pedidos de clientes |
| Reportes | Gráficos de ventas e indicadores |
| Bot de WhatsApp | Atención y consultas de clientes |

## Arquitectura

    Celular (escáner) ──► Nube (Flask + SQLite) ◄──► PC (ERP de escritorio)
                                  ▲
    WhatsApp ──► Meta Cloud API ──► Bot en Render

| Parte | Tecnología |
|---|---|
| ERP de escritorio | Python, Tkinter, SQLite |
| Panel web y API | Flask en PythonAnywhere |
| Bot | Flask en Render, WhatsApp Cloud API |
| Ejecutable para Windows | PyInstaller |

## Bot de WhatsApp (este repositorio)

| Archivo | Contenido |
|---|---|
| `app_kiosco.py` | Aplicación Flask que carga el bot |
| `bot_kiosco.py` | Lógica y webhook de WhatsApp |
| `requirements.txt` | Dependencias |

### Despliegue en Render

1. Crear un *Web Service* conectado a este repositorio.
2. Build command: `pip install -r requirements.txt`
3. Start command: `gunicorn app_kiosco:app`
4. Cargar las variables de entorno.
5. Configurar el webhook en Meta for Developers.
6. Probar que `/bot/ping` responda `ok`.

### Variables de entorno

| Variable | Uso |
|---|---|
| `WA_TOKEN` | Token de acceso de WhatsApp Cloud API |
| `WA_PHONE_ID` | Identificador del número de WhatsApp |
| `WA_APP_SECRET` | Validación de los mensajes que envía Meta |
| `WA_VERIFY_TOKEN` | Verificación del webhook |

## Seguridad

- No subir al repositorio claves, tokens ni bases de datos (`.db`).
- Las credenciales se cargan como variables de entorno.

## Hoja de ruta

- [ ] Definir la base de datos en la nube para el bot
- [ ] Completar la sincronización entre celular, nube y PC
- [ ] Recordatorios automáticos de vencimientos (ARM)
- [ ] Separar deudores en gestión e incobrables
- [ ] Datos aislados por comercio, usuarios y permisos
- [ ] Planes y suscripciones SaaS
- [ ] Facturación electrónica ARCA
