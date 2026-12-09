import { CloudOff, Laptop, Plus, QrCode, Signature, Smartphone, TriangleAlert, Wifi } from "lucide-react"
import { AnimatePresence, motion } from "motion/react"
import qrcode from "qrcode-generator"
import { useEffect, useMemo, useRef, useState, type ReactNode, type Ref } from "react"
import { ApiError } from "@/api/client"
import { hasFixtureFlag } from "@/api/fixtureFlag"
import { cancelPairing, revokeDevice, startPairing } from "@/api/harness"
import { refusalText } from "@/api/refusals"
import type { Devices, Pairing, PairedDevice } from "@/api/types"
import { useResource } from "@/api/useResource"
import { DataView, Details, EmptyState, PageTitle, Text } from "@/components/ui"
import { useI18n } from "@/i18n"
import { useLayout } from "@/lib/layout"
import { btn, card, muted, Note, strong, Tile } from "@/phone/ui"
import { formatInstant } from "@/lib/format"
import { dur, ease } from "@/lib/motion"
import { formatLeft, useCountdown } from "@/lib/useNow"
import { useToasts } from "@/state/toasts"
import { useOnce } from "./setup/common"

/** The QR code, drawn here from the address the server returned (an SVG path: the CSP allows no
 * `data:` image). Dark modules on a white tile with the four-module quiet zone, in both themes. */
export function Qr({ text, label }: { text: string; label: string }) {
  const { size, path } = useMemo(() => {
    const qr = qrcode(0, "M")
    qr.addData(text)
    qr.make()
    const count = qr.getModuleCount()
    let d = ""
    for (let row = 0; row < count; row += 1) {
      for (let col = 0; col < count; col += 1) if (qr.isDark(row, col)) d += `M${col} ${row}h1v1h-1z`
    }
    return { size: count, path: d }
  }, [text])
  return (
    <svg role="img" aria-label={label} viewBox={`-4 -4 ${size + 8} ${size + 8}`} className="size-56 shrink-0 rounded-kit-md" shapeRendering="crispEdges">
      <rect x={-4} y={-4} width={size + 8} height={size + 8} fill="#fff" />
      <path d={path} fill="#000" />
    </svg>
  )
}

function PairingPanel(props: { pairing: Pairing; renew: () => void; close: () => void }) {
  const { t } = useI18n()
  const left = useCountdown(props.pairing.expires_at)
  const phone = useLayout() === "phone"
  return (
    <div className={phone ? "flex flex-col items-center gap-4 border-b border-kit-border p-4" : "flex flex-col items-center gap-4 border-b border-line p-4 md:flex-row md:items-start md:p-5"} data-testid="pairing">
      {left.expired ? null : <Qr text={props.pairing.url} label={t("devicesQr")} />}
      <div className={phone ? "flex w-full flex-col gap-3" : "hy-stack gap-3"}>
        {left.expired ? (
          <p className={phone ? `text-[16px] font-semibold ${strong}` : "hy-title"}>{t("devicesExpired")}</p>
        ) : (
          <>
            <p className={phone ? `text-[16px] leading-[22px] ${strong}` : "hy-secondary text-ink"}>{t("devicesScan")}</p>
            {/* The demo's address is a sample: say so, or a scan ends on "site can't be reached". Inline, so
                the production build folds it to false and drops it. */}
            {import.meta.env.MODE === "demo" || (import.meta.env.DEV && hasFixtureFlag(window.location.search)) ? <p className={phone ? "text-[14px] text-kit-warning" : "hy-meta text-warning"}>{t("devicesDemoQr")}</p> : null}
            <p className={phone ? `text-[14px] tabular-nums ${muted}` : "hy-meta"} role="timer" aria-live="off">
              {t("devicesLeft", { left: formatLeft(left.remainingMs, t) })}
            </p>
          </>
        )}
        <span className={phone ? "flex gap-2 [&>button]:flex-1" : "hy-row gap-2"}>
          {left.expired ? (
            <button type="button" className={phone ? btn.primary : "hy-btn hy-btn--primary min-h-12 lg:min-h-10"} onClick={props.renew}>
              {t("devicesNewCode")}
            </button>
          ) : null}
          <button type="button" className={phone ? btn.secondary : "hy-btn min-h-12 lg:min-h-10"} onClick={props.close}>
            {t("devicesClose")}
          </button>
        </span>
      </div>
    </div>
  )
}

// Row and confirmation motion adapted from ObsidianUI's active-sessions block (MIT).
// Rows come in and leave by opacity and a few pixels of travel; the rows below close the gap by
// `layout` (a transform), never by animating height. Under reduced motion only the fade is left.
const swap = {
  initial: { opacity: 0, y: 4 },
  animate: { opacity: 1, y: 0 },
  exit: { opacity: 0, y: -4, transition: { duration: dur.instant } },
  transition: { duration: dur.base, ease: ease.out },
} as const

function DeviceRow(props: { device: PairedDevice; onRevoke: (device: PairedDevice) => Promise<void>; ref?: Ref<HTMLLIElement> }) {
  const { t, zone } = useI18n()
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const phone = useLayout() === "phone"
  const ghost = phone ? btn.secondary : "hy-btn hy-btn--ghost min-h-12 lg:min-h-9"
  // Swapping Remove for its question moves focus with it, and Cancel puts it back.
  const moved = useRef(false)
  const focusIfMoved = (el: HTMLButtonElement | null) => {
    if (el && moved.current) {
      moved.current = false
      el.focus()
    }
  }
  const { device } = props
  const seen = device.last_seen_at
    ? t("devicesSeen", { when: formatInstant(device.last_seen_at, zone) })
    : t("devicesNeverSeen")
  return (
    <motion.li
      ref={props.ref}
      layout="position"
      className={phone ? "relative flex flex-wrap items-center gap-3 px-4 py-3" : "hy-list__row relative flex-wrap items-center"}
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, x: 8, transition: { duration: dur.fast, ease: ease.in } }}
      transition={{ duration: dur.base, ease: ease.out }}
    >
      {phone ? (
        <Tile icon={Smartphone} />
      ) : (
        <span className="hy-list__icon" aria-hidden="true">
          <Smartphone />
        </span>
      )}
      <div className={phone ? "min-w-0 flex-1" : "hy-list__body min-w-0"}>
        <b className={phone ? `text-[16px] font-medium ${strong}` : undefined}>
          <Text value={device.label} />
        </b>
        <br />
        <span className={phone ? `text-[14px] ${muted}` : "hy-meta"}>
          {t("devicesPaired", { when: formatInstant(device.paired_at, zone) })} · {seen}
        </span>
      </div>
      <AnimatePresence initial={false} mode="popLayout">
        {confirming ? (
          <motion.div key="confirm" {...swap} className={phone ? "flex w-full flex-wrap items-center gap-2 [&>button]:flex-1" : "hy-row w-full items-center gap-2 md:w-auto"} role="group" aria-label={t("devicesRevokeLabel", { label: device.label })}>
            <span className={phone ? `w-full text-[14px] ${strong}` : "hy-secondary text-ink"}>{t("devicesRevokeConfirm", { label: device.label })}</span>
            <button
              type="button"
              className={phone ? btn.danger : "hy-btn hy-btn--danger min-h-12 lg:min-h-9"}
              disabled={busy}
              onClick={() => {
                setBusy(true)
                void props.onRevoke(device).finally(() => setBusy(false))
              }}
            >
              {t("devicesRevoke")}
            </button>
            <button
              ref={focusIfMoved}
              type="button"
              className={ghost}
              onClick={() => {
                moved.current = true
                setConfirming(false)
              }}
            >
              {t("cancel")}
            </button>
          </motion.div>
        ) : (
          // A wrapper, because popLayout puts its own ref on the presence child.
          <motion.span key="action" {...swap} className="inline-flex">
            <button
              ref={focusIfMoved}
              type="button"
              className={ghost}
              aria-label={t("devicesRevokeLabel", { label: device.label })}
              onClick={() => {
                moved.current = true
                setConfirming(true)
              }}
            >
              {t("devicesRevoke")}
            </button>
          </motion.span>
        )}
      </AnimatePresence>
    </motion.li>
  )
}

/**
 * "Your phone, your network": the pairing model of AD-39 drawn as what it is, this computer and the
 * phone on one home Wi-Fi with nothing in between, and the three facts it rests on. The drawing is
 * decoration (the facts say the same in words); its link moves only while a pairing code is open,
 * in answer to the owner, and not under reduced motion. The plain-HTTP limit is one line, in full
 * under Details. It sits under the list: the screen leads with what the owner came to do.
 */
/** The latest release's signed APK. A fixed public address: the install QR carries no secret, the
 * pairing QR stays the only one that does. */
export const ANDROID_APP_URL = "https://github.com/RodrigoSousa0/personal-assistant-agent/releases/latest/download/john-ai.apk"

function AndroidApp() {
  const { t } = useI18n()
  return (
    <section className="hy-glass hy-glass--card w-full max-w-3xl overflow-clip" aria-labelledby="android-app-title">
      <div className="jc-panel-head border-b border-line">
        <h2 className="hy-title" id="android-app-title">
          {t("devicesAppTitle")}
        </h2>
      </div>
      <div className="hy-stack gap-3 p-4 md:p-5">
        <Qr text={ANDROID_APP_URL} label={t("devicesAppQr")} />
        <a className="hy-meta break-all" href={ANDROID_APP_URL} rel="noreferrer">
          {ANDROID_APP_URL}
        </a>
        <ol className="hy-secondary">
          <li>{t("devicesAppStep1")}</li>
          <li>{t("devicesAppStep2")}</li>
        </ol>
      </div>
    </section>
  )
}

function Network({ pairing, phones, address }: { pairing: boolean; phones: number; address: string | null }) {
  const { t } = useI18n()
  return (
    <section className="jc-net w-full max-w-3xl" aria-labelledby="net-title" data-testid="network">
      <h2 className="hy-title" id="net-title">
        {t("devicesWhereTitle")}
      </h2>
      <div className="jc-net__map" aria-hidden="true" data-pairing={pairing ? "true" : undefined}>
        <span className="jc-net__node">
          <Laptop />
          {t("devicesThisComputer")}
        </span>
        <span className="jc-net__link">
          <span className="jc-net__wifi">
            <Wifi />
            {t("devicesHomeWifi")}
          </span>
          {address ? <span className="hy-meta tabular-nums">{t("devicesListening", { address })}</span> : null}
        </span>
        <span className="jc-net__node" data-on={phones > 0 ? "true" : undefined}>
          <Smartphone />
          {t("devicesYourPhone")}
        </span>
      </div>
      <ul className="jc-net__facts">
        <li>
          <QrCode aria-hidden="true" />
          {t("devicesFactQr")}
        </li>
        <li>
          <CloudOff aria-hidden="true" />
          {t("devicesFactLocal")}
        </li>
        <li>
          <Signature aria-hidden="true" />
          {t("devicesFactSigned")}
        </li>
      </ul>
      {/* One line says the limit; the full threat model is a tap away. */}
      <div className="jc-net__note">
        <TriangleAlert aria-hidden="true" />
        <div className="hy-stack gap-1">
          <span>{t("devicesHttpShort")}</span>
          <Details>
            <p>{t("devicesHttp")}</p>
          </Details>
        </div>
      </div>
    </section>
  )
}

/** More → Devices (AD-39 item 5), loopback only: pair a phone by QR code, see and revoke phones. */
export function DevicesScreen({ back }: { back: ReactNode }) {
  const { t } = useI18n()
  const toasts = useToasts()
  const resource = useResource<Devices>("/devices")
  const phone = useLayout() === "phone"
  const [pairing, setPairing] = useState<{ answer: Pairing; had: number } | null>(null)
  // Which sentence the banner shows: a 503 is the home-network listener (no private address on
  // this computer, or it could not listen), anything else is John not answering.
  const [failed, setFailed] = useState<"devicesFailed" | "devicesNoNetwork" | null>(null)
  const count = resource.data?.devices.length ?? 0

  // The list re-reads every 5 s; a new device means the phone paired, so the code is put away.
  useEffect(() => {
    if (pairing !== null && count > pairing.had) setPairing(null)
  }, [count, pairing])

  // Leaving the screen with a code open ends it on the server too, as Close does.
  const open = useRef(false)
  useEffect(() => {
    open.current = pairing !== null
  }, [pairing])
  useEffect(() => () => {
    if (open.current) void cancelPairing().catch(() => undefined)
  }, [])

  const starting = useOnce()
  const pair = () =>
    starting.run(async () => {
      setFailed(null)
      try {
        setPairing({ answer: await startPairing(), had: count })
      } catch (error) {
        setFailed(error instanceof ApiError && error.status === 503 ? "devicesNoNetwork" : "devicesFailed")
      }
    })

  // Closing the QR also ends the code on the server, so a photo of the screen pairs nothing.
  const close = async () => {
    setPairing(null)
    try {
      await cancelPairing()
    } catch {
      // the code still expires on its own within five minutes
    }
    resource.retry()
  }

  const revoke = async (device: PairedDevice) => {
    try {
      await revokeDevice(device.id)
      toasts.push({ text: t("devicesRevoked", { label: device.label }) })
    } catch (error) {
      toasts.push({ text: refusalText(t, error instanceof ApiError ? error : new ApiError(0, "source_unavailable", "")) })
    }
    resource.retry()
  }

  const pairButton = (
    <button type="button" className={phone ? btn.primary : "hy-btn hy-btn--primary min-h-12 lg:min-h-10"} disabled={starting.busy} onClick={() => void pair()}>
      <Plus aria-hidden="true" />
      {t("devicesPair")}
    </button>
  )

  return (
    <>
      {back}
      <PageTitle>{t("moreDevices")}</PageTitle>
      {failed !== null && phone ? (
        <Note icon={TriangleAlert} tone="warning" role="alert">
          {t(failed)}
        </Note>
      ) : failed !== null ? (
        <p className="hy-banner hy-banner--warning max-w-3xl" role="alert">
          <TriangleAlert aria-hidden="true" />
          <span className="hy-banner__body">{t(failed)}</span>
        </p>
      ) : null}
      <DataView
        resource={resource}
        isEmpty={(d) => d.devices.length === 0 && pairing === null}
        empty={
          <EmptyState icon={Smartphone} title={t("devicesEmptyTitle")} body={t("devicesEmptyBody")}>
            {pairButton}
          </EmptyState>
        }
      >
        {(data) => (
          <section className={phone ? `${card} overflow-clip` : "hy-glass hy-glass--card w-full max-w-3xl overflow-clip"} aria-label={t("devicesList")}>
            <div className={phone ? "flex flex-wrap items-center justify-between gap-2 border-b border-kit-border px-4 py-3" : "jc-panel-head flex flex-wrap items-center justify-between gap-2 border-b border-line"}>
              <p className={phone ? `text-[16px] font-semibold ${strong}` : "hy-title"}>{t("devicesList")}</p>
              {pairing === null ? pairButton : null}
            </div>
            {pairing ? (
              <PairingPanel pairing={pairing.answer} renew={() => void pair()} close={() => void close()} />
            ) : null}
            <ul className={phone ? "relative divide-y divide-kit-border" : "hy-list relative"}>
              <AnimatePresence initial={false} mode="popLayout">
                {data.devices.map((device) => (
                  <DeviceRow key={device.id} device={device} onRevoke={revoke} />
                ))}
              </AnimatePresence>
            </ul>
          </section>
        )}
      </DataView>
      <AndroidApp />
      <Network pairing={pairing !== null} phones={count} address={resource.data?.address ?? null} />
    </>
  )
}
