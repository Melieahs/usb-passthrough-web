# Maintainer: cyu <cyu@localhost>
pkgname=usb-passthrough-web
pkgver=1.0.0
pkgrel=1
pkgdesc="Web UI to manage USB passthrough for KVM/libvirt virtual machines"
arch=('any')
url="https://github.com/Melieahs/usb-passthrough-web"
license=('MIT')
depends=('python' 'libvirt')
optdepends=('ufw: 限制网页访问来源')
install="$pkgname.install"
source=("$pkgname-$pkgver.tar.gz")
sha256sums=('d7fc2f27bc066aca2418ee2923a1638de0617633b8c5f783ce47fb9ac8378d58')

package() {
  cd "$srcdir/$pkgname-$pkgver"

  install -Dm755 usb-passthrough-web.py "$pkgdir/usr/bin/usb-passthrough-web"
  install -Dm644 LICENSE             "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
  install -Dm644 README.md           "$pkgdir/usr/share/doc/$pkgname/README.md"
  install -Dm644 usb-passthrough-web.service "$pkgdir/usr/lib/systemd/user/$pkgname.service"
}
