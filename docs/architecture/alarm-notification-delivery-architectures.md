# SiteMapper — Arquitectura de Notificación de Alarmas

**Documento:** Diseño de arquitectura para notificación de alarmas  
**Estado:** Diseño de referencia / V1 parcialmente implementado  
**Producto base:** SiteMapper  
**Relación con Telxius:** Fuera del baseline contractual y fuera del UAT v1.3  
**Objetivo:** Permitir la notificación de alarmas bajo distintos niveles de conectividad sin exigir acceso a Internet desde SiteMapper.  
**As-built V1:** [Notification Connectors V1](../notification-connectors-v1/README.md)

---


> **Estado de implementación V1 (2026-12-14):** el diseño ya tiene implementación para Local/Browser, Webhook LAN, Syslog, SMTP LAN, SNMPv2c y el cliente HTTPS hacia un Relay segregado. El Relay servidor, WhatsApp/SMS/Teams, GSM/Out-of-Band y Data Diode permanecen fuera del V1. Para el límite real de software, consultar el paquete As-Built enlazado arriba.

# 1. Contexto

SiteMapper opera normalmente dentro de una red operacional donde pueden existir restricciones severas de conectividad.

Un cliente puede encontrarse en cualquiera de estos escenarios:

1. SiteMapper no tiene Internet, pero se permite una máquina o VM intermedia con acceso WAN.
2. La instalación debe permanecer completamente aislada de Internet.
3. El cliente ya dispone de infraestructura corporativa de monitoreo/notificación.
4. Se requiere notificación externa, pero la red operacional no puede conectarse bajo ningún concepto a Internet.

Por tanto, la arquitectura de alarmas **no puede asumir Internet como requisito obligatorio**.

El principio rector es:

> **La generación, persistencia y gestión de alarmas debe funcionar siempre de manera local. Los mecanismos de entrega externos son adaptadores opcionales.**

---

# 2. Principio arquitectónico

SiteMapper debe separar dos responsabilidades:

```text
DETECTAR / GESTIONAR ALARMA
            ≠
ENTREGAR NOTIFICACIÓN EXTERNA
```

El núcleo debe ser independiente de SMTP, WhatsApp, SMS, Teams, SNMP, Internet o cualquier otro mecanismo específico.

```mermaid
flowchart LR
    T["Telemetry / Devices"]
    AE["Alarm Engine"]
    AS["Alarm Store"]
    NB["Notification Bus"]

    T --> AE
    AE --> AS
    AE --> NB

    NB --> LOCAL["Local / Browser"]
    NB --> LAN["LAN / NMS"]
    NB --> RELAY["WAN Relay"]
    NB --> OOB["Out-of-Band"]

    RELAY --> EXT["Servicios externos"]
    OOB --> MOBILE["Red celular / externa"]
```

El `Alarm Engine` debe funcionar aunque todos los adaptadores externos estén desactivados.

---

# 3. Modelo base obligatorio

Independientemente de la arquitectura elegida, SiteMapper debe mantener:

- generación de alarmas;
- severidad;
- timestamps;
- fuente de la alarma;
- valor medido;
- umbral asociado;
- estado;
- persistencia;
- histórico;
- acknowledgment;
- usuario que realiza el ACK;
- resolución/clear;
- auditoría;
- reintentos de notificación cuando corresponda.

Estados candidatos de alarma:

```text
RAISED
ACKNOWLEDGED
CLEARED
```

El estado de entrega de una notificación es independiente:

```text
PENDING
DELIVERING
DELIVERED
FAILED
RETRYING
```

Por tanto:

```text
Alarm State ≠ Notification State
```

Una falla de WhatsApp, SMTP o Internet **nunca debe cambiar el estado real de una alarma**.

---

# 4. Contrato mínimo de evento

Los adaptadores no deben recibir toda la topología o configuración de SiteMapper.

Ejemplo:

```json
{
  "eventId": "ALM-20261211-00241",
  "event": "alarm.raised",
  "severity": "critical",
  "site": "LURIN",
  "source": "QDF-2/B3",
  "alarmCode": "HIGH_CURRENT",
  "message": "Current threshold exceeded",
  "value": 48.7,
  "unit": "A",
  "threshold": 45,
  "occurredAt": "2026-12-11T15:44:00-05:00"
}
```

Principio:

> **Cada canal recibe únicamente la información necesaria para generar la notificación.**

---

# 5. Arquitectura A — Notification Relay con WAN

## 5.1 Concepto

SiteMapper permanece completamente sin WAN.

Una segunda máquina, VM o appliance tiene conectividad hacia la red donde está SiteMapper y salida controlada hacia Internet.

SiteMapper únicamente envía eventos hacia esta máquina.

```mermaid
flowchart LR
    subgraph OT["RED OPERACIONAL / OT"]
        SM["TFARM04 / VM<br/>SiteMapper<br/>SIN WAN"]
        OB["Notification Outbox"]
        SM --> OB
    end

    FW["Firewall / ACL"]

    subgraph DMZ["ZONA RELAY / DMZ"]
        NR["Notification Relay"]
        Q["Queue / Retry"]
        NR --> Q
    end

    NET["Internet"]
    SMTP["SMTP"]
    WA["WhatsApp"]
    SMS["SMS"]
    TEAMS["Teams / Otros"]

    OB -->|"HTTPS / Event Push"| FW
    FW --> NR

    NR -->|"WAN outbound"| NET

    NET --> SMTP
    NET --> WA
    NET --> SMS
    NET --> TEAMS

    NR -.->|"NEW CONNECTION<br/>DENY"| FW
    FW -.->|"DENY"| SM
```

## 5.2 Regla de seguridad

El Relay **no debe poder iniciar una nueva conexión hacia SiteMapper**.

Ejemplo:

```text
SiteMapper → Relay TCP/8443       ALLOW
Relay → SiteMapper ESTABLISHED    ALLOW
Relay → SiteMapper NEW            DENY
Internet → SiteMapper             DENY
SiteMapper → Internet             DENY
Relay → Internet TCP/443          ALLOW
```

La comunicación TCP necesariamente permite respuestas de una sesión iniciada desde SiteMapper.

La propiedad buscada es:

> **No initiation from Relay toward SiteMapper.**

## 5.3 El Relay NO es un router

```mermaid
flowchart TB
    SM["SiteMapper<br/>192.168.50.20"]
    NIC1["NIC OT<br/>192.168.50.10"]
    NR["Notification Relay<br/>IP Forwarding OFF"]
    NIC2["NIC WAN/DMZ<br/>10.20.30.10"]
    WAN["Internet"]

    SM --> NIC1
    NIC1 --> NR
    NR --> NIC2
    NIC2 --> WAN

    WAN -.->|"No route"| SM
```

Requisitos:

```text
IP forwarding = OFF
NAT OT→WAN = OFF
No default gateway hacia Internet en SiteMapper
No credenciales externas en SiteMapper
Firewall obligatorio
```

## 5.4 Qué queda dentro de SiteMapper

```text
Alarm Engine
Persistent Outbox
Event Sender
Relay health status
Delivery state
```

## 5.5 Qué queda en el Relay

```text
Event Ingress
Persistent Queue
Retry
Routing
Templates
SMTP Adapter
WhatsApp Adapter
SMS Adapter
Teams/Webhook Adapter
External credentials
Internet connectivity
```

## 5.6 Alcance

### Incluye

- notificación externa;
- aislamiento de SiteMapper;
- múltiples canales;
- reintentos;
- colas;
- escalamiento;
- centralización de credenciales.

### No incluye

- acceso remoto a SiteMapper;
- comandos desde Internet;
- administración remota del Site;
- routing hacia OT;
- VPN hacia SiteMapper.

## 5.7 Ventajas

- SiteMapper continúa aislado.
- Mucha flexibilidad.
- Permite WhatsApp, email, SMS API, Teams, etc.
- Las credenciales externas quedan fuera del sistema OT.
- Falla WAN no afecta SiteMapper.

## 5.8 Limitaciones

- Se necesita una VM, servidor o appliance adicional.
- Existe una nueva pieza que operar.
- Requiere configuración de firewall.
- Debe mantenerse el Relay.

---

# 6. Arquitectura B — Air-Gapped / 100 % local

## 6.1 Concepto

No existe:

```text
Internet
WAN
Cloud
WhatsApp
SMS API
Servicio externo
Relay
```

Todo ocurre dentro de la LAN.

```mermaid
flowchart LR
    SM["SiteMapper"]
    LAN["LAN operacional"]
    NOC["PC NOC"]
    MNT["PC Mantenimiento"]
    SUP["PC Supervisor"]
    WALL["Pantalla / Dashboard"]

    SM --> LAN
    LAN --> NOC
    LAN --> MNT
    LAN --> SUP
    LAN --> WALL
```

## 6.2 Canales posibles

### SiteMapper UI

- banner;
- popup;
- contador;
- alarma visual;
- sonido;
- histórico;
- acknowledgment.

### Browser notifications

```text
SiteMapper
   ↓
WebSocket / SSE
   ↓
Browser
   ↓
Desktop Notification
```

### Sonido

```text
WARNING
→ aviso visual

CRITICAL
→ aviso visual + señal sonora
```

### Pantalla NOC

```text
ACTIVE ALARMS

CRITICAL    2
WARNING     5
INFO        3
```

## 6.3 Alcance

### Incluye

- alarma completa;
- gestión;
- histórico;
- ACK;
- operación LAN;
- alarmas en tiempo real.

### No incluye

- personas fuera de la LAN;
- correo externo;
- WhatsApp;
- SMS;
- Teams externo;
- servicios cloud.

## 6.4 Restricción fundamental

Si el cliente prohíbe simultáneamente:

```text
Internet
WAN
Cellular
Radio
PSTN
Satellite
Servicios externos
```

entonces:

> **Es físicamente imposible notificar a una persona situada fuera de la red aislada.**

No es una limitación de SiteMapper. Es una propiedad del aislamiento requerido por el cliente.

---

# 7. Arquitectura C — Infraestructura existente del cliente

## 7.1 Concepto

SiteMapper no gestiona Internet y tampoco necesita un Relay nuestro.

Entrega la alarma a infraestructura que el cliente ya posee.

```mermaid
flowchart LR
    SM["SiteMapper<br/>SIN WAN"]
    LAN["LAN"]
    NMS["NMS / SIEM / SOC<br/>Infraestructura cliente"]
    ROUTER["Sistema corporativo<br/>de notificaciones"]

    MAIL["Email"]
    SMS["SMS"]
    WA["WhatsApp"]
    TEAMS["Teams"]

    SM -->|"SNMP Trap<br/>Syslog<br/>Webhook LAN"| LAN
    LAN --> NMS
    NMS --> ROUTER

    ROUTER --> MAIL
    ROUTER --> SMS
    ROUTER --> WA
    ROUTER --> TEAMS
```

# 8. Integraciones candidatas

SiteMapper podría entregar mediante:

```text
SNMP Trap
Syslog
Webhook HTTPS LAN
SMTP LAN
MQTT interno
```

Para infraestructura de telecom/datacenter, los primeros candidatos deberían ser:

```text
SNMP Trap
Syslog
Webhook LAN
```

---

# 9. División de responsabilidades

## SiteMapper

Responsable de:

```text
detección
severidad
timestamp
identificación de fuente
persistencia
ACK
clear
histórico
generación de evento
```

## Cliente

Responsable de:

```text
NMS
SIEM
SOC
servidor SMTP
distribución corporativa
Internet
WhatsApp
SMS
Teams
escalamiento externo
```

La frontera contractual puede definirse como:

> **SiteMapper garantiza la generación y entrega del evento al punto de integración definido por el cliente. La distribución posterior corresponde a la infraestructura corporativa de notificaciones del cliente.**

---

# 10. Ventajas de Arquitectura C

Es probablemente el mejor escenario para clientes empresariales que ya poseen infraestructura.

No necesitamos mantener:

```text
WhatsApp tokens
SMTP externo
SIM
Internet
Twilio
Meta APIs
Microsoft APIs
certificados externos
servicios cloud
```

SiteMapper simplemente se comporta como otra fuente de eventos empresariales.

---

# 11. Limitaciones

- Depende de infraestructura existente.
- Requiere coordinación con IT/NOC/SOC.
- El cliente debe proporcionar destino y protocolo.
- Podemos controlar la entrega al NMS, pero no necesariamente lo que sucede después.

---

# 12. Arquitectura D — Out-of-Band independiente

## 12.1 Concepto

El cliente quiere:

```text
SiteMapper sin Internet
OT sin Internet
```

pero necesita:

```text
notificar usuarios externos
```

La solución es utilizar un canal físicamente independiente.

```mermaid
flowchart LR
    SM["SiteMapper<br/>SIN WAN"]
    OOB["Gateway Out-of-Band"]
    MODEM["Módem GSM / LTE"]
    MOBILE["Red celular"]
    OPS["Operador"]

    SM -->|"Interfaz controlada"| OOB
    OOB --> MODEM
    MODEM --> MOBILE
    MOBILE --> OPS
```

---

# 13. Canal posible

El caso más sencillo:

```text
SiteMapper
    ↓
Gateway GSM
    ↓
SMS
    ↓
Operador
```

El Gateway puede contener:

```text
SIM
módem GSM/LTE
software mínimo
cola local
plantillas
```

---

# 14. Variante de mayor aislamiento

Si se requiere minimizar aún más la relación de red:

```mermaid
flowchart LR
    SM["SiteMapper"]
    SERIAL["Serial / USB<br/>Interfaz limitada"]
    GW["Gateway GSM"]
    CELL["Red Celular"]
    USER["Operador"]

    SM --> SERIAL
    SERIAL --> GW
    GW --> CELL
    CELL --> USER
```

Esto elimina incluso la necesidad de que el Gateway celular sea un peer IP completo dentro de la red SiteMapper.

---

# 15. Alcance

### Incluye

- notificación externa;
- independencia de Internet corporativo;
- separación de OT;
- SMS directo.

### No incluye necesariamente

- WhatsApp;
- email;
- navegación Web;
- acceso remoto;
- cloud.

---

# 16. Ventajas y limitaciones

## Ventajas

- Camino independiente.
- Puede funcionar durante una caída de Internet corporativo.
- SiteMapper continúa sin WAN.
- Útil para alarmas realmente críticas.

## Limitaciones

- Hardware adicional.
- SIM.
- Cobertura celular.
- Costo recurrente del operador.
- Mantenimiento de módem/gateway.

---

# 17. Comparación global

| Característica                    |   A — Relay WAN | B — Air-Gapped | C — Infra Cliente |   D — Out-of-Band |
| --------------------------------- | --------------: | -------------: | ----------------: | ----------------: |
| Internet en SiteMapper            |              ❌ |             ❌ |                ❌ |                ❌ |
| Servicio externo posible          |              ✅ |             ❌ |                ✅ |                ✅ |
| Hardware nuestro adicional        |        Opcional |             ❌ |                ❌ |                ✅ |
| Nueva VM posible                  |              ✅ |             ❌ |                ❌ |          Opcional |
| WhatsApp                          |              ✅ |             ❌ |   Depende cliente | No necesariamente |
| Email externo                     |              ✅ |             ❌ |   Depende cliente | No necesariamente |
| SMS                               |          ✅ API |             ❌ |   Depende cliente |                ✅ |
| SNMP                              |              ✅ |             ✅ |                ✅ |          Opcional |
| NMS/SIEM                          |              ✅ |             ✅ |                ✅ |          Opcional |
| Funciona sin Internet corporativo | Solo localmente |             ✅ |   Depende cliente |                ✅ |
| Puede notificar fuera del Site    |              ✅ |             ❌ |                ✅ |                ✅ |
| Complejidad SiteMapper            |            Baja |           Baja |              Baja |              Baja |
| Complejidad infraestructura       |           Media |           Baja |        Baja/Media |             Media |
| Aislamiento OT                    |            Alto |         Máximo |              Alto |          Muy alto |

---

# 18. Árbol de decisión

```mermaid
flowchart TD
    START["Cliente requiere notificaciones"]
    A{"¿Necesita avisar<br/>fuera de la LAN?"}
    B["Arquitectura B<br/>Air-Gapped"]
    C{"¿Cliente ya posee<br/>NMS / SIEM / SMTP / SOC?"}
    D["Arquitectura C<br/>Infraestructura Cliente"]
    E{"¿Permite una VM / Gateway<br/>con WAN?"}
    F["Arquitectura A<br/>Notification Relay"]
    G{"¿Permite canal celular<br/>independiente?"}
    H["Arquitectura D<br/>Out-of-Band"]
    I["Solo notificación local posible"]

    START --> A
    A -->|"NO"| B
    A -->|"SÍ"| C
    C -->|"SÍ"| D
    C -->|"NO"| E
    E -->|"SÍ"| F
    E -->|"NO"| G
    G -->|"SÍ"| H
    G -->|"NO"| I
```

---

# 19. Orden recomendado de evaluación comercial

Antes de proponer hardware o servicios adicionales, preguntar:

1. **¿El cliente ya dispone de NMS, SIEM, SOC, SMTP Relay o plataforma corporativa de alarmas?**  
   Si la respuesta es sí → **Arquitectura C**.

2. **¿Se permite una VM, appliance o servidor segregado con conectividad a Internet?**  
   Si la respuesta es sí → **Arquitectura A**.

3. **Si Internet está completamente prohibido, ¿la notificación puede limitarse a usuarios dentro de la LAN?**  
   Si la respuesta es sí → **Arquitectura B**.

4. **Si necesita alcanzar personas externas, ¿se permite un canal Out-of-Band independiente como GSM/SMS?**  
   Si la respuesta es sí → **Arquitectura D**.

Si tampoco se permite un canal externo:

> **La notificación externa es técnicamente imposible.**

---

# 20. Arquitectura objetivo de SiteMapper

No deben existir cuatro implementaciones diferentes del Alarm Engine.

Debe existir:

```mermaid
flowchart LR
    TELE["Telemetry"]
    ENGINE["Alarm Engine"]
    STORE["Alarm Store"]
    BUS["Notification Bus"]

    LOCAL["Local Adapter"]
    NMS["NMS Adapter"]
    RELAY["Relay Adapter"]
    OOB["OOB Adapter"]

    TELE --> ENGINE
    ENGINE --> STORE
    ENGINE --> BUS

    BUS --> LOCAL
    BUS --> NMS
    BUS --> RELAY
    BUS --> OOB
```

Todos los canales son plugins/adapters.

---

# 21. Adaptadores candidatos

Estructura conceptual:

```text
notifications/
│
├── domain/
│   ├── AlarmEvent
│   ├── Notification
│   ├── Severity
│   └── DeliveryState
│
├── application/
│   ├── NotificationService
│   ├── RoutingPolicy
│   ├── RetryPolicy
│   └── EscalationPolicy
│
└── adapters/
    ├── local/
    ├── browser/
    ├── smtp/
    ├── snmp/
    ├── syslog/
    ├── webhook/
    ├── relay/
    └── gsm/
```

No necesariamente todos deben desarrollarse en la primera versión.

---

# 22. Capacidad mínima recomendada

Independientemente de cuál opción compre el cliente, SiteMapper debería incluir:

```text
Alarm Engine
Alarm Store
Alarm UI
ACK
Clear
History
Notification Bus
Local Adapter
Persistent Outbox
```

Esto constituye la base.

Después se activan adapters.

---

# 23. Perfiles de despliegue

## PROFILE 1 — LOCAL

```text
Alarm Engine
+ UI
+ Browser notification
+ LAN realtime
```

Internet:

```text
NO
```

## PROFILE 2 — ENTERPRISE LAN

```text
LOCAL
+ SNMP
+ Syslog
+ SMTP LAN
+ Webhook LAN
```

Internet:

```text
NO requerido
```

## PROFILE 3 — EXTERNAL RELAY

```text
ENTERPRISE
+ Notification Relay
+ SMTP externo
+ WhatsApp
+ SMS API
+ Teams
```

Internet en SiteMapper:

```text
NO
```

Internet en Relay:

```text
YES
```

## PROFILE 4 — OUT-OF-BAND

```text
LOCAL
+ Gateway GSM
+ SMS
```

Internet:

```text
NO requerido
```

Red celular:

```text
YES
```

---

# 24. Escalamiento

La arquitectura permite posteriormente políticas como:

```yaml
critical:
  immediate:
    - local

  enterprise:
    - snmp

  external:
    - sms
    - email

  if_unacknowledged_after: 5m
  escalate_to:
    - supervisor

warning:
  immediate:
    - local
    - email

info:
  immediate:
    - local
```

Ejemplo operacional:

```text
15:31:00 CRITICAL QDF-2/B3
          ↓
15:31:00 alarma almacenada
          ↓
15:31:01 notificación local
          ↓
15:31:02 NMS informado
          ↓
15:31:03 email enviado
          ↓
15:36:00 todavía sin ACK
          ↓
15:36:01 supervisor notificado
```

---

# 25. Persistencia y tolerancia a fallos

Una alarma nunca debe perderse porque un canal esté caído.

```mermaid
flowchart LR
    ALARM["Alarm Engine"]
    DB["Alarm Store"]
    OUT["Persistent Outbox"]
    CHANNEL["Notification Channel"]
    DONE["DELIVERED"]
    RETRY["RETRYING"]

    ALARM --> DB
    ALARM --> OUT
    OUT -->|"Try"| CHANNEL
    CHANNEL -->|"Success"| DONE
    CHANNEL -->|"Failure"| RETRY
    RETRY --> OUT
```

Ejemplo:

```text
WAN DOWN

Alarm A → PENDING
Alarm B → PENDING
Alarm C → PENDING

WAN RESTORED

Alarm A → DELIVERED
Alarm B → DELIVERED
Alarm C → DELIVERED
```

---

# 26. Seguridad

## SiteMapper

```text
No Internet requerido
No tokens WhatsApp
No SMTP credentials externos
No SMS API keys
No inbound Internet
No remote commands
```

## Notification event

```text
Schema fijo
Payload mínimo
Validation
Authentication
Timestamp
Event ID
Integrity protection
```

## Relay

Si existe:

```text
Firewall
Minimal exposed ports
IP forwarding disabled
No arbitrary command execution
No remote-control API hacia SiteMapper
Persistent queue
Secrets protected
Logs
```

---

# 27. Data diode

Una ACL/firewall proporciona **unidireccionalidad lógica y de confianza**, pero no unidireccionalidad física absoluta.

Si un cliente exige:

> Bajo ninguna circunstancia un dispositivo externo puede generar tráfico físicamente de regreso hacia OT.

entonces entramos en otra categoría:

```text
NETWORK DATA DIODE
```

```mermaid
flowchart LR
    OT["SiteMapper / OT"]
    DIODE["Hardware Data Diode<br/>ONE WAY"]
    DMZ["Notification System"]
    WAN["External Networks"]

    OT --> DIODE
    DIODE --> DMZ
    DMZ --> WAN
```

Esto debe tratarse como un requerimiento de ciberseguridad especializado, no como la configuración estándar.

---

# 28. Responsabilidad contractual recomendada

## SiteMapper Core

Garantiza:

```text
detección
persistencia
visualización
ACK
histórico
generación de eventos
```

## Adapter contratado

Garantiza:

```text
entrega hasta el endpoint acordado
```

## Infraestructura externa

La responsabilidad debe delimitarse.

Ejemplo:

```text
SiteMapper
    ↓
SNMP Trap
    ↓
NMS CLIENTE
───────────── frontera contractual
    ↓
Email / SMS / SOC
```

Nuestra responsabilidad termina cuando:

```text
NMS recibió el evento correctamente
```

si ese es el alcance contratado.

---

# 29. Qué NO debe formar parte automáticamente del baseline

El siguiente alcance debe considerarse adicional:

```text
Notification Relay
WhatsApp
SMS
SMTP externo
GSM Gateway
SNMP integration
SIEM integration
Escalation workflows
External delivery monitoring
```

No debe asumirse como parte del UAT existente de SiteMapper/Telxius.

---

# 30. Recomendación de producto

SiteMapper debería diseñarse siguiendo este orden:

```text
1. LOCAL FIRST
      ↓
2. STANDARD LAN INTEGRATIONS
      ↓
3. CUSTOMER INFRASTRUCTURE
      ↓
4. OPTIONAL EXTERNAL RELAY
      ↓
5. OPTIONAL OUT-OF-BAND
```

Nunca:

```text
SiteMapper → Internet
```

como dependencia obligatoria.

---

# 31. Estrategia recomendada por escenario

### Cliente corporativo con NMS

```text
Arquitectura C
```

Primera opción.

### Cliente sin NMS pero permite zona WAN segregada

```text
Arquitectura A
```

### Cliente completamente aislado

```text
Arquitectura B
```

### Cliente completamente aislado pero exige notificación externa

```text
Arquitectura D
```

### Cliente con requerimiento de aislamiento físico extremo

```text
Data Diode
```

como solución especializada.

---

# 32. Modelo comercial resultante

El producto puede presentarse en capas:

```text
SiteMapper Alarm Core
│
├── Local Notification Pack
│
├── Enterprise Integration Pack
│   ├── SNMP
│   ├── Syslog
│   ├── SMTP LAN
│   └── Webhooks
│
├── External Notification Relay
│   ├── Email
│   ├── WhatsApp
│   ├── SMS API
│   └── Teams
│
└── Out-of-Band Pack
    └── GSM / SMS
```

Esto permite vender capacidad adicional sin alterar el core de SiteMapper.

---

# 33. Decisión arquitectónica propuesta

La arquitectura de SiteMapper debe asumir:

> **Internet = opcional.**

> **Alarmas locales = obligatorias.**

> **Canales externos = adapters.**

> **SiteMapper nunca necesita exposición directa a WAN.**

Y adoptar como patrón:

```text
Telemetry
    ↓
Alarm Engine
    ↓
Persistent Alarm Store
    ↓
Notification Bus
    ↓
┌──────────────┬──────────────┬──────────────┬──────────────┐
Local          Customer NMS   WAN Relay      Out-of-Band
```

Con ello, un mismo SiteMapper puede ser desplegado desde una instalación completamente air-gapped hasta una implementación con WhatsApp, SMS y correo externo sin modificar el dominio principal del producto.

---

# 34. Resumen ejecutivo

Existen cuatro caminos principales:

## A — Notification Relay

```text
SiteMapper → Relay → Internet
```

Para máxima capacidad externa manteniendo OT aislado.

## B — Air-Gapped

```text
SiteMapper → LAN
```

Para instalaciones totalmente aisladas.

## C — Customer Infrastructure

```text
SiteMapper → NMS/SIEM/SMTP Cliente → canales corporativos
```

Preferido cuando el cliente ya posee infraestructura.

## D — Out-of-Band

```text
SiteMapper → GSM Gateway → SMS
```

Para notificación externa sin conectar la red operacional a Internet.

La arquitectura correcta no escoge uno de estos caminos de manera rígida.

La arquitectura correcta crea:

> **un Alarm Engine único + múltiples adapters de salida.**

Ese diseño permite que SiteMapper mantenga la misma lógica, seguridad y operación independientemente de las restricciones de conectividad de cada cliente.

---

# 35. Boundary de este documento

Este documento describe una **línea adicional de producto** y no modifica el baseline cerrado de SiteMapper/Telxius.

En particular:

- no modifica el UAT v1.3;
- no agrega casos retroactivamente a la aceptación Telxius;
- no implica que Telxius haya contratado Notification Relay, WhatsApp, SMS, GSM, NMS/SIEM integration o data diode;
- cualquier implementación futura de estas capacidades debe tener su propio alcance, aceptación y evidencia.
