import { CloudOff, Laptop, Plus, QrCode, Signature, Smartphone, TriangleAlert, Wifi } from "lucide-react"
import qrcode from "qrcode-generator"
import { useEffect, useMemo, useState, type ReactNode } from "react"
import { ApiError } from "@/api/client"
import { revokeDevice, startPairing } from "@/api/harness"
import { refusalText } from "@/api/refusals"
import type { Devices, Pairing, PairedDevice } from "@/api/types"
import { useResource } from "@/api/useResource"
import { DataView, Details, EmptyState, PageTitle, Text } from "@/components/ui"
import { useI18n } from "@/i18n"
import { formatInstant } from "@/lib/format"
import { formatLeft, useCountdown } from "@/lib/useNow"
import { useToasts } from "@/state/toasts"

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
    <svg role="img" aria-label={label} viewBox={`-4 -4 ${size + 8} ${size + 8}`} className="size-56 shrink-0 rounded-lg" shapeRendering="crispEdges">
      <rect x={-4} y={-4} width={size + 8} height={size + 8} fill="#fff" />
      <path d={path} fill="#000" />
    </svg>
  )
}

function PairingPanel(props: { pairing: Pairing; renew: () => void; close: () => void }) {
  const { t } = useI18n()
  const left = useCountdown(props.pairing.expires_at)
  return (
    <div className="flex flex-col items-center gap-4 border-b border-line p-4 md:flex-row md:items-start md:p-5" data-testid="pairing">
      {left.expired ? null : <Qr text={props.pairing.url} label={t("devicesQr")} />}
      <div className="hy-stack gap-3">
        {left.expired ? (
          <p className="hy-title">{t("devicesExpired")}</p>
        ) : (
          <>
            <p className="hy-secondary text-ink">{t("devicesScan")}</p>
            <p className="hy-meta" role="timer" aria-live="off">
              {t("devicesLeft", { left: formatLeft(left.remainingMs, t) })}
            </p>
          </>
        )}
        <span className="hy-row gap-2">
          {left.expired ? (
            <button type="button" className="hy-btn hy-btn--primary min-h-12 md:min-h-10" onClick={props.renew}>
              {t("devicesNewCode")}
            </button>
          ) : null}
          <button type="button" className="hy-btn min-h-12 md:min-h-10" onClick={props.close}>
            {t("devicesClose")}
          </button>
        </span>
      </div>
    </div>
  )
}

function DeviceRow(props: { device: PairedDevice; onRevoke: (device: PairedDevice) => Promise<void> }) {
  const { t, language, zone } = useI18n()
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const { device } = props
  const seen = device.last_seen_at
    ? t("devicesSeen", { when: formatInstant(device.last_seen_at, zone, language) })
    : t("devicesNeverSeen")
  return (
    <li className="hy-list__row flex-wrap items-center">
      <span className="hy-list__icon" aria-hidden="true">
        <Smartphone />
      </span>
      <div className="hy-list__body min-w-0">
        <b>
          <Text value={device.label} />
        </b>
        <br />
        <span className="hy-meta">
          {t("devicesPaired", { when: formatInstant(device.paired_at, zone, language) })} · {seen}
        </span>
      </div>
      {confirming ? (
        <div className="hy-row w-full items-center gap-2 md:w-auto" role="group" aria-label={t("devicesRevokeLabel", { label: device.label })}>
          <span className="hy-secondary text-ink">{t("devicesRevokeConfirm", { label: device.label })}</span>
          <button
            type="button"
            className="hy-btn hy-btn--danger min-h-12 md:min-h-9"
            disabled={busy}
            onClick={() => {
              setBusy(true)
              void props.onRevoke(device).finally(() => setBusy(false))
            }}
          >
            {t("devicesRevoke")}
          </button>
          <button type="button" className="hy-btn hy-btn--ghost min-h-12 md:min-h-9" onClick={() => setConfirming(false)}>
            {t("cancel")}
          </button>
        </div>
      ) : (
        <button
          type="button"
          className="hy-btn hy-btn--ghost min-h-12 md:min-h-9"
          aria-label={t("devicesRevokeLabel", { label: device.label })}
          onClick={() => setConfirming(true)}
        >
          {t("devicesRevoke")}
        </button>
      )}
    </li>
  )
}

/**
 * "Your phone, your network": the pairing model of AD-39 drawn as what it is, this computer and the
 * phone on one home Wi-Fi with nothing in between, and the three facts it rests on. The drawing is
 * decoration (the facts say the same in words); its link moves only while a pairing code is open,
 * in answer to the owner, and not under reduced motion. The plain-HTTP limit is one line, in full
 * under Details. It sits under the list: the screen leads with what the owner came to do.
 */
function Network({ pairing, phones }: { pairing: boolean; phones: number }) {
  const { t } = useI18n()
  return (
    <section className="jc-net max-w-3xl" aria-labelledby="net-title" data-testid="network">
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
  const [pairing, setPairing] = useState<{ answer: Pairing; had: number } | null>(null)
  const [failed, setFailed] = useState(false)
  const count = resource.data?.devices.length ?? 0

  // The list re-reads every 5 s; a new device means the phone paired, so the code is put away.
  useEffect(() => {
    if (pairing !== null && count > pairing.had) setPairing(null)
  }, [count, pairing])

  const pair = async () => {
    setFailed(false)
    try {
      setPairing({ answer: await startPairing(), had: count })
    } catch {
      setFailed(true)
    }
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
    <button type="button" className="hy-btn hy-btn--primary min-h-12 md:min-h-10" onClick={() => void pair()}>
      <Plus aria-hidden="true" />
      {t("devicesPair")}
    </button>
  )

  return (
    <>
      {back}
      <PageTitle>{t("moreDevices")}</PageTitle>
      {failed ? (
        <p className="hy-banner hy-banner--warning max-w-3xl" role="alert">
          <TriangleAlert aria-hidden="true" />
          <span className="hy-banner__body">{t("devicesFailed")}</span>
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
          <section className="hy-glass hy-glass--card max-w-3xl overflow-clip" aria-label={t("devicesList")}>
            <div className="jc-panel-head flex flex-wrap items-center justify-between gap-2 border-b border-line">
              <p className="hy-title">{t("devicesList")}</p>
              {pairing === null ? pairButton : null}
            </div>
            {pairing ? (
              <PairingPanel pairing={pairing.answer} renew={() => void pair()} close={() => setPairing(null)} />
            ) : null}
            <ul className="hy-list">
              {data.devices.map((device) => (
                <DeviceRow key={device.id} device={device} onRevoke={revoke} />
              ))}
            </ul>
          </section>
        )}
      </DataView>
      <Network pairing={pairing !== null} phones={count} />
    </>
  )
}
