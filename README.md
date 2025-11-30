# VM to Container/MicroVM Converter

[![CI](https://github.com/yourusername/vm-converter/actions/workflows/ci.yml/badge.svg)](https://github.com/yourusername/vm-converter/actions/workflows/ci.yml)
[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

仮想マシンイメージをDockerコンテナまたはFirecracker microVMに自動変換するツールです。
サービス、ネットワーク設定、ユーザーアカウントなど、元のVMの状態を可能な限り再現します。

[English](#english) | [日本語](#日本語)

## 特徴

- **複数のVMイメージ形式に対応**
  - QCOW2 (KVM/QEMU)
  - VMDK (VMware)
  - VDI (VirtualBox)
  - RAW/IMG

- **サービスの自動検出と移行**
  - systemdサービスの解析
  - init.dスクリプトの解析
  - サービス依存関係の解決
  - 起動順序の最適化

- **ネットワーク設定の移行**
  - インターフェース設定の抽出
  - DNS設定
  - 公開ポートの検出
  - hostsファイルの移行

- **出力形式**
  - Docker (Dockerfile + docker-compose.yml)
  - Firecracker (rootfs.ext4 + vm_config.json)

## 必要要件

### システム要件

```bash
# Ubuntu/Debian
sudo apt install qemu-utils rsync

# RHEL/CentOS/Fedora
sudo dnf install qemu-img rsync

# Pythonパッケージ
pip install -r requirements.txt
```

### 権限

VMイメージのマウントにはroot権限が必要です。

## 使用方法

### 基本的な使用方法

```bash
# Dockerに変換
sudo python3 vm_converter.py ubuntu-server.qcow2 -o ./output -f docker

# Firecrackerに変換
sudo python3 vm_converter.py centos.vmdk -o ./output -f firecracker

# 両方の形式に変換
sudo python3 vm_converter.py debian.vdi -o ./output -f both
```

### オプション

| オプション | 説明 | デフォルト |
|-----------|------|-----------|
| `-o, --output` | 出力ディレクトリ | ./converted |
| `-f, --format` | 出力形式 (docker/firecracker/both) | docker |
| `-v, --verbose` | 詳細出力を有効化 | False |

### 出力例

#### Docker変換

```
output/
└── docker/
    ├── Dockerfile          # メインのDockerfile
    ├── docker-compose.yml  # Compose設定
    ├── entrypoint.sh       # サービス起動スクリプト
    ├── rootfs.tar          # ルートファイルシステム
    └── build.sh            # ビルドスクリプト
```

#### Firecracker変換

```
output/
└── firecracker/
    ├── rootfs.ext4         # ルートファイルシステムイメージ
    ├── vm_config.json      # VM設定
    ├── start.sh            # 起動スクリプト
    └── setup_network.sh    # ネットワーク設定
```

## Docker変換後の実行

```bash
cd output/docker

# ビルド
./build.sh
# または
docker build -t converted-vm:latest .

# 実行
docker run -d --name my-vm converted-vm:latest

# Docker Composeで実行
docker-compose up -d
```

## Firecracker変換後の実行

```bash
cd output/firecracker

# カーネルがない場合はダウンロード
# (start.shが自動的にダウンロードします)

# ネットワーク設定
sudo ./setup_network.sh

# 起動
sudo ./start.sh
```

## 変換の制限事項

### Docker変換時の制限

1. **カーネル依存の機能**: カーネルモジュールやカスタムカーネルパラメータは移行されません
2. **特権操作**: 一部のシステムコールは制限されます
3. **systemd**: 完全なsystemdはコンテナ内で動作しないため、supervisordまたはカスタムentrypointで代替
4. **デバイスアクセス**: ハードウェアデバイスへの直接アクセスは制限されます

### Firecracker変換時の制限

1. **単一プロセス最適化**: Firecrackerは軽量VMを想定しているため、多数のサービスには不向き
2. **ネットワーク**: 専用のネットワーク設定が必要
3. **ストレージ**: ブロックデバイスのみサポート

## 高度な使用方法

### マルチサービスVMの変換

複数の主要サービスを持つVMは、自動的に適切な戦略で変換されます：

- **単一コンテナ**: 1つの主要サービスの場合
- **マルチコンテナ**: 2-5個の独立したサービスの場合
- **ハイブリッド**: 多数のサービスをグループ化

### カスタム設定

生成された設定ファイルを必要に応じて編集してください：

1. `docker-compose.yml`: ポートマッピング、ボリューム、環境変数
2. `Dockerfile`: ベースイメージ、追加のパッケージ
3. `entrypoint.sh`: サービス起動順序、初期化処理

## トラブルシューティング

### イメージのマウントに失敗する

```bash
# NBDモジュールをロード
sudo modprobe nbd max_part=8

# 使用中のNBDデバイスを確認
lsblk | grep nbd
```

### サービスが起動しない

1. `analysis_report.json`で検出されたサービスを確認
2. `entrypoint.sh`の起動コマンドを確認
3. ログを確認: `docker logs <container_name>`

### ネットワーク接続の問題

1. 公開ポートが正しくマッピングされているか確認
2. コンテナ内でサービスが`0.0.0.0`でリッスンしているか確認

## ライセンス

MIT License

## 貢献

プルリクエストを歓迎します。大きな変更を加える前に、まずissueを作成して変更内容を議論してください。

---

<a name="english"></a>
## English

### Overview

VM Converter automatically converts virtual machine images to Docker containers or Firecracker microVMs while preserving services, network configurations, user accounts, and other VM states as much as possible.

### Features

- **Multiple VM image formats supported**
  - QCOW2 (KVM/QEMU)
  - VMDK (VMware)
  - VDI (VirtualBox)
  - RAW/IMG

- **Automatic service detection and migration**
  - systemd service analysis
  - init.d script analysis
  - Service dependency resolution
  - Startup order optimization

- **Network configuration migration**
  - Interface configuration extraction
  - DNS settings
  - Exposed port detection
  - hosts file migration

### Installation

```bash
# Clone the repository
git clone https://github.com/yourusername/vm-converter.git
cd vm-converter

# Install dependencies
pip install -e .

# Or install system dependencies manually
# Ubuntu/Debian
sudo apt install qemu-utils rsync

# RHEL/CentOS/Fedora
sudo dnf install qemu-img rsync
```

### Quick Start

```bash
# Convert to Docker
sudo vm-converter ubuntu-server.qcow2 -o ./output -f docker

# Convert to Firecracker
sudo vm-converter centos.vmdk -o ./output -f firecracker

# Convert to both formats
sudo vm-converter debian.vdi -o ./output -f both
```

### Contributing

Pull requests are welcome. For major changes, please open an issue first to discuss what you would like to change.

### License

[MIT](LICENSE)
