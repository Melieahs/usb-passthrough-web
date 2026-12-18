# Maintainer: cyu <cyu@localhost>
pkgname=usb-passthrough-web
pkgver=1.0.0
pkgrel=2
pkgdesc="Web UI to manage USB passthrough for KVM/libvirt virtual machines"
arch=('any')
url="https://github.com/Melieahs/usb-passthrough-web"
license=('MIT')
depends=('python' 'libvirt')
optdepends=('ufw: 限制网页访问来源')
install="$pkgname.install"
source=("usb-passthrough-web.py"
        "usb-passthrough-web.service"
        "README.md"
        "LICENSE")
sha256sums=('SKIP' 'SKIP' 'SKIP' 'SKIP')

package() {
  install -Dm755 "$srcdir/usb-passthrough-web.py"      "$pkgdir/usr/bin/usb-passthrough-web"
  install -Dm644 "$srcdir/LICENSE"                       "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
  install -Dm644 "$srcdir/README.md"                     "$pkgdir/usr/share/doc/$pkgname/README.md"
  install -Dm644 "$srcdir/usb-passthrough-web.service"  "$pkgdir/usr/lib/systemd/user/$pkgname.service"
}
