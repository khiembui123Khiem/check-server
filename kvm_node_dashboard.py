#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import time
import json
import threading
from collections import defaultdict

from flask import Flask, render_template_string, jsonify
import psutil

# Thử kết nối libvirt (read-only). Nếu không có, sẽ fallback parse ps.
try:
    import libvirt
    HAVE_LIBVIRT = True
    CONN = libvirt.openReadOnly("qemu:///system")
except Exception:
    HAVE_LIBVIRT = False
    CONN = None

REFRESH_SECONDS = 5.0    # tần suất cập nhật số liệu
HTTP_PORT = 8080

app = Flask(__name__)

HTML = r"""
<!doctype html>
<html lang="vi">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>KVM Node Dashboard</title>
    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
    <style>
      body { background: #0b1220; color:#e5e7eb; }
      .card { background: #121a2b; border: 1px solid #1f2a44; border-radius: 16px; }
      .metric { font-size: 1.8rem; font-weight: 700; }
      .sub { color:#9aa4b2; }
      .pill { padding:.25rem .6rem; border-radius:999px; background:#1a2440; color:#cbd5e1; font-size:.8rem; }
      th, td { vertical-align: middle; }
      .badge-ok { background:#0ea5e9; }
      .badge-hot { background:#f59e0b; }
      .badge-max { background:#ef4444; }
      a { color: #93c5fd; text-decoration: none; }
      a:hover { text-decoration: underline; }
      .footer { color:#64748b; }
    </style>
  </head>
  <body>
    <div class="container py-4">
      <div class="d-flex align-items-center mb-4">
        <h2 class="me-3">KVM Node Dashboard</h2>
        <span class="pill">Virtualizor / libvirt</span>
      </div>

      <!-- Top metrics -->
      <div class="row g-3">
        <div class="col-md-3">
          <div class="card p-3 h-100">
            <div class="sub">CPU đang dùng</div>
            <div id="cpu_used" class="metric">--%</div>
            <div class="sub">Idle: <span id="cpu_idle">--%</span></div>
          </div>
        </div>
        <div class="col-md-3">
          <div class="card p-3 h-100">
            <div class="sub">RAM</div>
            <div class="metric"><span id="ram_used">--</span> / <span id="ram_total">--</span></div>
            <div class="sub">Còn trống: <span id="ram_free">--</span></div>
          </div>
        </div>
        <div class="col-md-3">
          <div class="card p-3 h-100">
            <div class="sub">SSD (sum FS)</div>
            <div class="metric"><span id="disk_used">--</span> / <span id="disk_total">--</span></div>
            <div class="sub">Còn trống: <span id="disk_free">--</span></div>
          </div>
        </div>
        <div class="col-md-3">
          <div class="card p-3 h-100">
            <div class="sub">Tổng VPS (Running)</div>
            <div id="vm_count" class="metric">--</div>
            <div class="sub">Cập nhật mỗi {{refresh}}s</div>
          </div>
        </div>
      </div>

      <!-- VM table -->
      <div class="card mt-4 p-3">
        <div class="d-flex justify-content-between align-items-center">
          <h5 class="mb-0">Danh sách VPS (sắp xếp theo CPU)</h5>
          <div class="sub">Hiển thị: core-equiv &amp; % theo vCPU được cấp</div>
        </div>
        <div class="table-responsive mt-3">
          <table class="table table-dark table-hover align-middle">
            <thead>
              <tr>
                <th style="width: 28%;">Tên / ID</th>
                <th style="width: 10%;">Trạng thái</th>
                <th style="width: 10%;">vCPU</th>
                <th style="width: 18%;">CPU core-equiv</th>
                <th style="width: 18%;">% / vCPU đã cấp</th>
                <th>Ghi chú</th>
              </tr>
            </thead>
            <tbody id="vm_tbody">
              <tr><td colspan="6" class="text-center sub">Đang tải...</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="mt-3 footer">Tip: %/vCPU = (core-equiv ÷ vCPU) × 100. Ví dụ 2.5 core trên VPS 2 vCPU → 125%.</div>
    </div>

    <script>
      async function loadData() {
        try {
          const res = await fetch('/api/metrics');
          const data = await res.json();

          // Top metrics
          document.getElementById('cpu_used').textContent = data.host.cpu_used.toFixed(1) + '%';
          document.getElementById('cpu_idle').textContent = (100 - data.host.cpu_used).toFixed(1) + '%';

          document.getElementById('ram_total').textContent = data.host.ram_total_h;
          document.getElementById('ram_used').textContent  = data.host.ram_used_h;
          document.getElementById('ram_free').textContent  = data.host.ram_free_h;

          document.getElementById('disk_total').textContent = data.host.disk_total_h;
          document.getElementById('disk_used').textContent  = data.host.disk_used_h;
          document.getElementById('disk_free').textContent  = data.host.disk_free_h;

          document.getElementById('vm_count').textContent = data.vms.length;

          // VM table
          const tbody = document.getElementById('vm_tbody');
          tbody.innerHTML = '';

          if (data.vms.length === 0) {
            tbody.innerHTML = '<tr><td colspan="6" class="text-center sub">Không có VPS đang chạy.</td></tr>';
          } else {
            data.vms.forEach(vm => {
              let badgeClass = 'badge-ok';
              if (vm.pct_of_alloc >= 100) badgeClass = 'badge-max';
              else if (vm.pct_of_alloc >= 70) badgeClass = 'badge-hot';

              const tr = document.createElement('tr');
              tr.innerHTML = `
                <td>
                  <div class="fw-semibold">${vm.name || '(no-name)'}</div>
                  <div class="sub">ID: ${vm.id}</div>
                </td>
                <td><span class="badge ${badgeClass}">${vm.state}</span></td>
                <td>${vm.vcpus}</td>
                <td>${vm.core_equiv.toFixed(2)} core</td>
                <td>${vm.pct_of_alloc.toFixed(1)}%</td>
                <td class="sub">${vm.note || ''}</td>
              `;
              tbody.appendChild(tr);
            });
          }
        } catch (e) {
          console.error(e);
        }
      }

      loadData();
      setInterval(loadData, {{refresh}} * 1000);
    </script>
  </body>
</html>
"""

def bytes2human(n):
    # Convert bytes to GiB/TiB pretty
    symbols = ('B','KiB','MiB','GiB','TiB','PiB')
    prefix = 1024.0
    i = 0
    while n >= prefix and i < len(symbols)-1:
        n /= prefix
        i += 1
    return f"{n:.1f} {symbols[i]}"

def host_metrics():
    # CPU: psutil already returns % used across all cores over 1 second
    cpu_used = psutil.cpu_percent(interval=1.0)

    vm = psutil.virtual_memory()
    ram_total = vm.total
    ram_used  = vm.total - vm.available
    ram_free  = vm.available

    # Sum physical filesystems (exclude tmpfs, squashfs, etc.)
    total = used = free = 0
    seen_mounts = set()
    for p in psutil.disk_partitions(all=False):
        fstype = (p.fstype or '').lower()
        if fstype in ('', 'tmpfs', 'devtmpfs', 'overlay', 'squashfs', 'proc', 'sysfs', 'cgroup2', 'cgroup'):
            continue
        if p.mountpoint in seen_mounts:
            continue
        try:
            du = psutil.disk_usage(p.mountpoint)
            total += du.total
            used  += du.used
            free  += du.free
            seen_mounts.add(p.mountpoint)
        except Exception:
            pass

    return {
        "cpu_used": cpu_used,
        "ram_total_h": bytes2human(ram_total),
        "ram_used_h":  bytes2human(ram_used),
        "ram_free_h":  bytes2human(ram_free),
        "disk_total_h": bytes2human(total),
        "disk_used_h":  bytes2human(used),
        "disk_free_h":  bytes2human(free),
    }

def list_vms_via_libvirt(interval=1.0):
    vms = []
    if not (HAVE_LIBVIRT and CONN):
        return vms

    try:
        doms = CONN.listAllDomains(0)
    except Exception:
        return vms

    # Sample cpuTime twice to compute delta
    snapshot1 = {}
    for d in doms:
        try:
            info = d.info()
            snapshot1[d.ID()] = {
                "cpuTime": info[4],   # ns
                "vcpus": info[3],     # number of vcpus
            }
        except Exception:
            pass

    time.sleep(interval)

    for d in doms:
        try:
            info2 = d.info()
            name = d.name()
            dom_id = d.ID()
            state_map = {
                libvirt.VIR_DOMAIN_NOSTATE: "no state",
                libvirt.VIR_DOMAIN_RUNNING: "running",
                libvirt.VIR_DOMAIN_BLOCKED: "blocked",
                libvirt.VIR_DOMAIN_PAUSED: "paused",
                libvirt.VIR_DOMAIN_SHUTDOWN: "shutdn",
                libvirt.VIR_DOMAIN_SHUTOFF: "shutoff",
                libvirt.VIR_DOMAIN_CRASHED: "crashed",
                libvirt.VIR_DOMAIN_PMSUSPENDED: "suspend",
            }
            state = state_map.get(info2[0], "unknown")
            vcpus = max(1, info2[3])
            cpu2  = info2[4]   # ns

            base = snapshot1.get(dom_id)
            if base:
                delta_ns = max(0, cpu2 - base["cpuTime"])
            else:
                delta_ns = 0

            # core-equivalent during `interval` seconds
            core_equiv = (delta_ns / 1e9) / interval  # e.g. 2.5 = ~2.5 core
            pct_of_alloc = min(999.9, (core_equiv / vcpus) * 100.0)

            vms.append({
                "name": name,
                "id": dom_id,
                "state": state,
                "vcpus": vcpus,
                "core_equiv": core_equiv,
                "pct_of_alloc": pct_of_alloc,
                "note": "",
            })
        except Exception:
            pass

    # sort by most CPU hungry (core_equiv desc)
    vms.sort(key=lambda x: x["core_equiv"], reverse=True)
    return vms

def list_vms_fallback_ps():
    """
    Fallback nếu không dùng được libvirt: parse ps cho qemu-system* %CPU (gần đúng).
    Không có vCPU cấp phát & core-equiv chuẩn, nhưng vẫn sắp xếp được.
    """
    import subprocess, shlex
    cmd = "ps -eo pid,pcpu,comm,args --sort=-pcpu"
    try:
        out = subprocess.check_output(shlex.split(cmd), text=True)
    except Exception:
        return []

    vms = []
    for line in out.splitlines()[1:]:
        parts = line.split(None, 3)
        if len(parts) < 4: continue
        pid, pcpu, comm, args = parts
        if "qemu-system" not in comm and "qemu-kvm" not in comm:
            continue
        try:
            pcpu = float(pcpu)
        except:
            continue
        name = args
        vms.append({
            "name": name[:64],
            "id": pid,
            "state": "running",
            "vcpus": "-",
            "core_equiv": pcpu/100.0,  # xấp xỉ
            "pct_of_alloc": pcpu,      # không chuẩn theo vCPU
            "note": "fallback ps (không có vCPU/libvirt)",
        })
    return vms[:100]

@app.route("/")
def index():
    return render_template_string(HTML, refresh=int(REFRESH_SECONDS))

@app.route("/api/metrics")
def api_metrics():
    host = host_metrics()
    if HAVE_LIBVIRT and CONN:
        vms = list_vms_via_libvirt(interval=1.0)
    else:
        vms = list_vms_fallback_ps()

    return jsonify({
        "host": host,
        "vms": vms,
        "using_libvirt": HAVE_LIBVIRT and (CONN is not None)
    })

if __name__ == "__main__":
    print(f"[+] KVM Node Dashboard running on 0.0.0.0:{HTTP_PORT}")
    app.run(host="0.0.0.0", port=HTTP_PORT, debug=False)
