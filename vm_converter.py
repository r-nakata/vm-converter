#!/usr/bin/env python3
"""
VM to Container/MicroVM Converter

This tool converts virtual machine images to:
- Docker containers
- Firecracker microVM images

It preserves:
- Running services (systemd/init.d)
- Network configurations
- User accounts and permissions
- Installed packages
- Environment variables
- Cron jobs
"""

import os
import sys
import json
import shutil
import subprocess
import tempfile
import argparse
import logging
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional
from enum import Enum

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


class OutputFormat(Enum):
    DOCKER = "docker"
    FIRECRACKER = "firecracker"
    BOTH = "both"


@dataclass
class ServiceInfo:
    """Information about a detected service"""
    name: str
    enabled: bool
    running: bool
    exec_start: str
    exec_stop: str = ""
    working_directory: str = "/"
    user: str = "root"
    environment: dict = field(default_factory=dict)
    dependencies: list = field(default_factory=list)
    ports: list = field(default_factory=list)


@dataclass
class NetworkConfig:
    """Network configuration extracted from VM"""
    interfaces: list = field(default_factory=list)
    dns_servers: list = field(default_factory=list)
    hostname: str = ""
    hosts_entries: list = field(default_factory=list)
    iptables_rules: list = field(default_factory=list)
    exposed_ports: list = field(default_factory=list)


@dataclass
class VMAnalysis:
    """Complete analysis of a VM image"""
    distro: str = ""
    distro_version: str = ""
    kernel_version: str = ""
    services: list = field(default_factory=list)
    network: NetworkConfig = field(default_factory=NetworkConfig)
    users: list = field(default_factory=list)
    packages: list = field(default_factory=list)
    cron_jobs: list = field(default_factory=list)
    environment_files: dict = field(default_factory=dict)
    mount_points: list = field(default_factory=list)


class VMImageHandler:
    """Handles mounting and extracting VM images"""
    
    SUPPORTED_FORMATS = ['.qcow2', '.vmdk', '.vdi', '.raw', '.img']
    
    def __init__(self, image_path: str):
        self.image_path = Path(image_path)
        self.mount_point = None
        self.nbd_device = None
        self.loop_device = None
        self.temp_raw = None
        
    def __enter__(self):
        self.mount()
        return self
        
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.unmount()
        
    def get_image_format(self) -> str:
        """Detect image format using qemu-img"""
        result = subprocess.run(
            ['qemu-img', 'info', '--output=json', str(self.image_path)],
            capture_output=True, text=True
        )
        if result.returncode == 0:
            info = json.loads(result.stdout)
            return info.get('format', 'unknown')
        return 'unknown'
    
    def mount(self) -> Path:
        """Mount the VM image and return the mount point"""
        self.mount_point = Path(tempfile.mkdtemp(prefix='vm_mount_'))
        image_format = self.get_image_format()
        
        logger.info(f"Detected image format: {image_format}")
        
        if image_format == 'qcow2':
            self._mount_qcow2()
        elif image_format == 'vmdk':
            self._mount_vmdk()
        elif image_format == 'vdi':
            self._mount_vdi()
        elif image_format in ['raw', 'unknown']:
            self._mount_raw()
        else:
            raise ValueError(f"Unsupported image format: {image_format}")
            
        return self.mount_point
    
    def _mount_qcow2(self):
        """Mount qcow2 image using NBD"""
        # Load nbd kernel module
        subprocess.run(['modprobe', 'nbd', 'max_part=8'], check=True)
        
        # Find available NBD device
        for i in range(16):
            nbd = f'/dev/nbd{i}'
            if not os.path.exists(f'{nbd}p1') and os.path.exists(nbd):
                self.nbd_device = nbd
                break
        
        if not self.nbd_device:
            raise RuntimeError("No available NBD device found")
        
        # Connect qcow2 to NBD
        subprocess.run([
            'qemu-nbd', '--connect', self.nbd_device, str(self.image_path)
        ], check=True)
        
        # Wait for partitions to appear
        subprocess.run(['partprobe', self.nbd_device], check=False)
        import time
        time.sleep(2)
        
        # Mount the main partition (usually first partition)
        self._mount_partition(self.nbd_device)
    
    def _mount_vmdk(self):
        """Mount VMDK by converting to raw first"""
        self.temp_raw = Path(tempfile.mktemp(suffix='.raw'))
        logger.info("Converting VMDK to raw format...")
        subprocess.run([
            'qemu-img', 'convert', '-f', 'vmdk', '-O', 'raw',
            str(self.image_path), str(self.temp_raw)
        ], check=True)
        self._mount_raw_file(self.temp_raw)
    
    def _mount_vdi(self):
        """Mount VDI by converting to raw first"""
        self.temp_raw = Path(tempfile.mktemp(suffix='.raw'))
        logger.info("Converting VDI to raw format...")
        subprocess.run([
            'qemu-img', 'convert', '-f', 'vdi', '-O', 'raw',
            str(self.image_path), str(self.temp_raw)
        ], check=True)
        self._mount_raw_file(self.temp_raw)
    
    def _mount_raw(self):
        """Mount raw image file"""
        self._mount_raw_file(self.image_path)
    
    def _mount_raw_file(self, raw_path: Path):
        """Mount a raw image file using loop device"""
        # Set up loop device
        result = subprocess.run(
            ['losetup', '--find', '--show', '--partscan', str(raw_path)],
            capture_output=True, text=True, check=True
        )
        self.loop_device = result.stdout.strip()
        
        # Wait for partitions
        subprocess.run(['partprobe', self.loop_device], check=False)
        import time
        time.sleep(1)
        
        self._mount_partition(self.loop_device)
    
    def _mount_partition(self, device: str):
        """Find and mount the root partition"""
        # List partitions
        result = subprocess.run(
            ['lsblk', '-J', '-o', 'NAME,FSTYPE,SIZE,MOUNTPOINT', device],
            capture_output=True, text=True
        )
        
        partitions = []
        if result.returncode == 0:
            data = json.loads(result.stdout)
            for dev in data.get('blockdevices', []):
                children = dev.get('children', [])
                for child in children:
                    if child.get('fstype') in ['ext4', 'ext3', 'xfs', 'btrfs']:
                        partitions.append(f"/dev/{child['name']}")
        
        # Try to mount partitions to find root
        partition_to_mount = None
        
        for part in partitions:
            temp_mount = tempfile.mkdtemp()
            try:
                subprocess.run(['mount', '-o', 'ro', part, temp_mount], 
                             check=True, capture_output=True)
                # Check if this is the root filesystem
                if os.path.exists(os.path.join(temp_mount, 'etc/os-release')):
                    partition_to_mount = part
                    subprocess.run(['umount', temp_mount], check=True)
                    break
                subprocess.run(['umount', temp_mount], check=True)
            except subprocess.CalledProcessError:
                pass
            finally:
                os.rmdir(temp_mount)
        
        if not partition_to_mount and partitions:
            partition_to_mount = partitions[0]
        
        if partition_to_mount:
            subprocess.run([
                'mount', '-o', 'ro', partition_to_mount, str(self.mount_point)
            ], check=True)
            logger.info(f"Mounted {partition_to_mount} at {self.mount_point}")
        else:
            # Try mounting the device directly
            subprocess.run([
                'mount', '-o', 'ro', device, str(self.mount_point)
            ], check=True)
    
    def unmount(self):
        """Unmount and cleanup"""
        if self.mount_point and self.mount_point.exists():
            subprocess.run(['umount', str(self.mount_point)], check=False)
            try:
                os.rmdir(self.mount_point)
            except OSError:
                pass
        
        if self.nbd_device:
            subprocess.run(['qemu-nbd', '--disconnect', self.nbd_device], check=False)
        
        if self.loop_device:
            subprocess.run(['losetup', '-d', self.loop_device], check=False)
        
        if self.temp_raw and self.temp_raw.exists():
            self.temp_raw.unlink()


class VMAnalyzer:
    """Analyzes a mounted VM image"""
    
    def __init__(self, mount_point: Path):
        self.root = mount_point
        self.analysis = VMAnalysis()
    
    def analyze(self) -> VMAnalysis:
        """Perform complete analysis of the VM"""
        logger.info("Starting VM analysis...")
        
        self._detect_distro()
        self._analyze_services()
        self._analyze_network()
        self._analyze_users()
        self._analyze_packages()
        self._analyze_cron()
        self._analyze_environment()
        self._analyze_mounts()
        
        logger.info(f"Analysis complete: {self.analysis.distro} {self.analysis.distro_version}")
        return self.analysis
    
    def _detect_distro(self):
        """Detect Linux distribution"""
        os_release = self.root / 'etc/os-release'
        if os_release.exists():
            content = os_release.read_text()
            for line in content.split('\n'):
                if line.startswith('ID='):
                    self.analysis.distro = line.split('=')[1].strip('"')
                elif line.startswith('VERSION_ID='):
                    self.analysis.distro_version = line.split('=')[1].strip('"')
        
        # Check kernel version
        kernel_dir = self.root / 'lib/modules'
        if kernel_dir.exists():
            versions = list(kernel_dir.iterdir())
            if versions:
                self.analysis.kernel_version = versions[0].name
    
    def _analyze_services(self):
        """Analyze systemd and init.d services"""
        services = []
        
        # Analyze systemd services
        systemd_paths = [
            self.root / 'etc/systemd/system',
            self.root / 'lib/systemd/system',
            self.root / 'usr/lib/systemd/system'
        ]
        
        for systemd_path in systemd_paths:
            if systemd_path.exists():
                for service_file in systemd_path.glob('*.service'):
                    service = self._parse_systemd_service(service_file)
                    if service:
                        services.append(service)
        
        # Check enabled services
        enabled_dir = self.root / 'etc/systemd/system/multi-user.target.wants'
        enabled_services = set()
        if enabled_dir.exists():
            for link in enabled_dir.iterdir():
                if link.is_symlink() or link.exists():
                    enabled_services.add(link.name.replace('.service', ''))
        
        for service in services:
            if service.name in enabled_services:
                service.enabled = True
        
        # Analyze init.d services
        initd_path = self.root / 'etc/init.d'
        if initd_path.exists():
            for script in initd_path.iterdir():
                if script.is_file() and script.name not in ['README', 'functions', 'rc', 'rcS']:
                    service = self._parse_initd_service(script)
                    if service:
                        # Check if already have this service from systemd
                        if not any(s.name == service.name for s in services):
                            services.append(service)
        
        self.analysis.services = services
    
    def _parse_systemd_service(self, service_file: Path) -> Optional[ServiceInfo]:
        """Parse a systemd service file"""
        try:
            content = service_file.read_text()
        except (IOError, UnicodeDecodeError):
            return None
        
        service = ServiceInfo(
            name=service_file.stem,
            enabled=False,
            running=False,  # Can't determine from static analysis
            exec_start=""
        )
        
        current_section = None
        
        for line in content.split('\n'):
            line = line.strip()
            
            if line.startswith('[') and line.endswith(']'):
                current_section = line[1:-1]
                continue
            
            if '=' not in line:
                continue
                
            key, value = line.split('=', 1)
            key = key.strip()
            value = value.strip()
            
            if current_section == 'Service':
                if key == 'ExecStart':
                    service.exec_start = value
                elif key == 'ExecStop':
                    service.exec_stop = value
                elif key == 'WorkingDirectory':
                    service.working_directory = value
                elif key == 'User':
                    service.user = value
                elif key == 'Environment':
                    if '=' in value:
                        env_key, env_val = value.split('=', 1)
                        service.environment[env_key.strip('"')] = env_val.strip('"')
                elif key == 'EnvironmentFile':
                    env_file = self.root / value.lstrip('/-')
                    if env_file.exists():
                        self._load_environment_file(env_file, service.environment)
            
            elif current_section == 'Unit':
                if key in ['After', 'Requires', 'Wants']:
                    deps = value.split()
                    service.dependencies.extend([d.replace('.service', '') for d in deps])
        
        # Skip services without ExecStart
        if not service.exec_start:
            return None
        
        return service
    
    def _parse_initd_service(self, script_path: Path) -> Optional[ServiceInfo]:
        """Parse an init.d script"""
        try:
            content = script_path.read_text()
        except (IOError, UnicodeDecodeError):
            return None
        
        # Basic parsing of init.d scripts
        service = ServiceInfo(
            name=script_path.name,
            enabled=False,
            running=False,
            exec_start=str(script_path)
        )
        
        # Try to find the main daemon command
        for line in content.split('\n'):
            if 'start-stop-daemon' in line and '--start' in line:
                # Extract the exec command
                if '--exec' in line:
                    parts = line.split('--exec')
                    if len(parts) > 1:
                        exec_path = parts[1].split()[0]
                        service.exec_start = exec_path.strip()
                        break
            elif line.strip().startswith('daemon '):
                parts = line.strip().split('daemon ')[1]
                service.exec_start = parts.split()[0]
                break
        
        # Check if enabled in rc.d
        rc_dirs = [
            self.root / 'etc/rc2.d',
            self.root / 'etc/rc3.d',
            self.root / 'etc/rc5.d'
        ]
        for rc_dir in rc_dirs:
            if rc_dir.exists():
                for link in rc_dir.iterdir():
                    if link.name.startswith('S') and script_path.name in link.name:
                        service.enabled = True
                        break
        
        return service
    
    def _load_environment_file(self, env_file: Path, env_dict: dict):
        """Load environment variables from a file"""
        try:
            content = env_file.read_text()
            for line in content.split('\n'):
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    env_dict[key.strip()] = value.strip().strip('"\'')
        except (IOError, UnicodeDecodeError):
            pass
    
    def _analyze_network(self):
        """Analyze network configuration"""
        network = NetworkConfig()
        
        # Get hostname
        hostname_file = self.root / 'etc/hostname'
        if hostname_file.exists():
            network.hostname = hostname_file.read_text().strip()
        
        # Get DNS servers
        resolv_conf = self.root / 'etc/resolv.conf'
        if resolv_conf.exists():
            for line in resolv_conf.read_text().split('\n'):
                if line.startswith('nameserver'):
                    network.dns_servers.append(line.split()[1])
        
        # Parse network interfaces (systemd-networkd)
        network_dir = self.root / 'etc/systemd/network'
        if network_dir.exists():
            for netfile in network_dir.glob('*.network'):
                network.interfaces.append(self._parse_networkd_file(netfile))
        
        # Parse netplan (Ubuntu)
        netplan_dir = self.root / 'etc/netplan'
        if netplan_dir.exists():
            for netplan in netplan_dir.glob('*.yaml'):
                network.interfaces.extend(self._parse_netplan(netplan))
        
        # Parse /etc/network/interfaces (Debian)
        interfaces_file = self.root / 'etc/network/interfaces'
        if interfaces_file.exists():
            network.interfaces.extend(self._parse_interfaces_file(interfaces_file))
        
        # Get hosts entries
        hosts_file = self.root / 'etc/hosts'
        if hosts_file.exists():
            for line in hosts_file.read_text().split('\n'):
                line = line.strip()
                if line and not line.startswith('#'):
                    network.hosts_entries.append(line)
        
        # Detect exposed ports from service configs
        network.exposed_ports = self._detect_exposed_ports()
        
        self.analysis.network = network
    
    def _parse_networkd_file(self, netfile: Path) -> dict:
        """Parse systemd-networkd configuration"""
        config = {'name': netfile.stem, 'type': 'networkd'}
        content = netfile.read_text()
        
        for line in content.split('\n'):
            if '=' in line:
                key, value = line.split('=', 1)
                key = key.strip().lower()
                value = value.strip()
                if key == 'address':
                    config['address'] = value
                elif key == 'gateway':
                    config['gateway'] = value
                elif key == 'dhcp':
                    config['dhcp'] = value.lower() == 'yes'
        
        return config
    
    def _parse_netplan(self, netplan_file: Path) -> list:
        """Parse netplan YAML configuration"""
        try:
            import yaml
            content = yaml.safe_load(netplan_file.read_text())
            interfaces = []
            
            network = content.get('network', {})
            for iface_type in ['ethernets', 'bonds', 'bridges', 'vlans']:
                for name, config in network.get(iface_type, {}).items():
                    iface = {'name': name, 'type': iface_type}
                    if config.get('dhcp4'):
                        iface['dhcp'] = True
                    if config.get('addresses'):
                        iface['addresses'] = config['addresses']
                    if config.get('gateway4'):
                        iface['gateway'] = config['gateway4']
                    interfaces.append(iface)
            
            return interfaces
        except ImportError:
            return []
        except Exception:
            return []
    
    def _parse_interfaces_file(self, interfaces_file: Path) -> list:
        """Parse Debian-style /etc/network/interfaces"""
        interfaces = []
        current_iface = None
        
        for line in interfaces_file.read_text().split('\n'):
            line = line.strip()
            if line.startswith('iface '):
                parts = line.split()
                if len(parts) >= 4:
                    current_iface = {
                        'name': parts[1],
                        'type': 'interfaces',
                        'method': parts[3]
                    }
                    interfaces.append(current_iface)
            elif current_iface and line.startswith('address '):
                current_iface['address'] = line.split()[1]
            elif current_iface and line.startswith('gateway '):
                current_iface['gateway'] = line.split()[1]
        
        return interfaces
    
    def _detect_exposed_ports(self) -> list:
        """Detect exposed ports from service configurations"""
        ports = set()
        
        # Check common service configs
        port_configs = [
            (self.root / 'etc/nginx/nginx.conf', ['listen']),
            (self.root / 'etc/apache2/ports.conf', ['Listen']),
            (self.root / 'etc/ssh/sshd_config', ['Port']),
            (self.root / 'etc/mysql/mysql.conf.d/mysqld.cnf', ['port']),
            (self.root / 'etc/postgresql', []),  # Check recursively
        ]
        
        # Nginx
        nginx_conf = self.root / 'etc/nginx'
        if nginx_conf.exists():
            for conf in nginx_conf.rglob('*.conf'):
                try:
                    content = conf.read_text()
                    for line in content.split('\n'):
                        if 'listen' in line:
                            # Extract port number
                            import re
                            match = re.search(r'listen\s+(\d+)', line)
                            if match:
                                ports.add(int(match.group(1)))
                except (IOError, UnicodeDecodeError):
                    pass
        
        # Apache
        apache_conf = self.root / 'etc/apache2/ports.conf'
        if apache_conf.exists():
            try:
                content = apache_conf.read_text()
                import re
                for match in re.finditer(r'Listen\s+(\d+)', content):
                    ports.add(int(match.group(1)))
            except (IOError, UnicodeDecodeError):
                pass
        
        # SSH
        ssh_conf = self.root / 'etc/ssh/sshd_config'
        if ssh_conf.exists():
            try:
                content = ssh_conf.read_text()
                for line in content.split('\n'):
                    if line.strip().startswith('Port '):
                        ports.add(int(line.split()[1]))
            except (IOError, UnicodeDecodeError):
                pass
        
        # Default SSH port if sshd exists
        if (self.root / 'usr/sbin/sshd').exists():
            ports.add(22)
        
        return sorted(list(ports))
    
    def _analyze_users(self):
        """Analyze user accounts"""
        passwd_file = self.root / 'etc/passwd'
        if passwd_file.exists():
            users = []
            for line in passwd_file.read_text().split('\n'):
                if ':' in line:
                    parts = line.split(':')
                    if len(parts) >= 7:
                        uid = int(parts[2])
                        # Include system users that run services and regular users
                        if uid >= 1000 or parts[0] in ['www-data', 'nginx', 'mysql', 'postgres']:
                            users.append({
                                'name': parts[0],
                                'uid': uid,
                                'gid': int(parts[3]),
                                'home': parts[5],
                                'shell': parts[6]
                            })
            self.analysis.users = users
    
    def _analyze_packages(self):
        """Detect installed packages"""
        packages = []
        
        # Debian/Ubuntu
        dpkg_status = self.root / 'var/lib/dpkg/status'
        if dpkg_status.exists():
            current_package = None
            for line in dpkg_status.read_text().split('\n'):
                if line.startswith('Package: '):
                    current_package = line.split(': ')[1]
                elif line.startswith('Status: ') and current_package:
                    if 'installed' in line:
                        packages.append(current_package)
                    current_package = None
        
        # RHEL/CentOS/Fedora
        rpm_db = self.root / 'var/lib/rpm'
        if rpm_db.exists() and not packages:
            # Just note that RPM packages exist
            packages.append('__RPM_BASED__')
        
        self.analysis.packages = packages[:100]  # Limit to first 100
    
    def _analyze_cron(self):
        """Analyze cron jobs"""
        cron_jobs = []
        
        # System crontab
        crontab = self.root / 'etc/crontab'
        if crontab.exists():
            for line in crontab.read_text().split('\n'):
                line = line.strip()
                if line and not line.startswith('#'):
                    cron_jobs.append({'source': 'system', 'entry': line})
        
        # Cron directories
        cron_dirs = ['cron.d', 'cron.daily', 'cron.hourly', 'cron.weekly', 'cron.monthly']
        for cron_dir in cron_dirs:
            cron_path = self.root / 'etc' / cron_dir
            if cron_path.exists():
                for cron_file in cron_path.iterdir():
                    if cron_file.is_file() and not cron_file.name.startswith('.'):
                        try:
                            content = cron_file.read_text()
                            cron_jobs.append({
                                'source': cron_dir,
                                'file': cron_file.name,
                                'content': content[:500]  # Limit size
                            })
                        except (IOError, UnicodeDecodeError):
                            pass
        
        # User crontabs
        cron_spool = self.root / 'var/spool/cron/crontabs'
        if cron_spool.exists():
            for user_cron in cron_spool.iterdir():
                if user_cron.is_file():
                    try:
                        content = user_cron.read_text()
                        cron_jobs.append({
                            'source': 'user',
                            'user': user_cron.name,
                            'content': content[:500]
                        })
                    except (IOError, UnicodeDecodeError):
                        pass
        
        self.analysis.cron_jobs = cron_jobs
    
    def _analyze_environment(self):
        """Analyze system environment files"""
        env_files = [
            'etc/environment',
            'etc/profile',
            'etc/bash.bashrc',
            'etc/profile.d'
        ]
        
        for env_file in env_files:
            path = self.root / env_file
            if path.exists():
                if path.is_file():
                    try:
                        self.analysis.environment_files[env_file] = path.read_text()[:1000]
                    except (IOError, UnicodeDecodeError):
                        pass
                elif path.is_dir():
                    for f in path.iterdir():
                        if f.is_file():
                            try:
                                self.analysis.environment_files[f"{env_file}/{f.name}"] = f.read_text()[:500]
                            except (IOError, UnicodeDecodeError):
                                pass
    
    def _analyze_mounts(self):
        """Analyze fstab for mount points"""
        fstab = self.root / 'etc/fstab'
        if fstab.exists():
            mounts = []
            for line in fstab.read_text().split('\n'):
                line = line.strip()
                if line and not line.startswith('#'):
                    parts = line.split()
                    if len(parts) >= 4:
                        mounts.append({
                            'device': parts[0],
                            'mount_point': parts[1],
                            'fs_type': parts[2],
                            'options': parts[3]
                        })
            self.analysis.mount_points = mounts


class DockerConverter:
    """Converts VM analysis to Docker format"""
    
    def __init__(self, analysis: VMAnalysis, mount_point: Path, output_dir: Path):
        self.analysis = analysis
        self.mount_point = mount_point
        self.output_dir = output_dir
        
    def convert(self):
        """Generate Docker artifacts"""
        logger.info("Generating Docker conversion...")
        
        self.output_dir.mkdir(parents=True, exist_ok=True)
        
        # Create rootfs tarball
        self._create_rootfs_tar()
        
        # Generate Dockerfile
        self._generate_dockerfile()
        
        # Generate entrypoint script
        self._generate_entrypoint()
        
        # Generate docker-compose.yml
        self._generate_compose()
        
        # Generate build script
        self._generate_build_script()
        
        logger.info(f"Docker conversion complete: {self.output_dir}")
    
    def _create_rootfs_tar(self):
        """Create a tarball of the root filesystem"""
        tar_path = self.output_dir / 'rootfs.tar'
        logger.info(f"Creating rootfs tarball: {tar_path}")
        
        subprocess.run([
            'tar', '-cf', str(tar_path),
            '-C', str(self.mount_point),
            '--exclude=./proc/*',
            '--exclude=./sys/*',
            '--exclude=./dev/*',
            '--exclude=./run/*',
            '--exclude=./tmp/*',
            '--exclude=./var/cache/*',
            '--exclude=./var/log/*',
            '.'
        ], check=True)
    
    def _generate_dockerfile(self):
        """Generate Dockerfile"""
        # Determine base image
        base_image = self._get_base_image()
        
        dockerfile_content = f'''# Auto-generated Dockerfile from VM image
# Original distro: {self.analysis.distro} {self.analysis.distro_version}
# Generated by vm-converter

FROM {base_image}

# Import the root filesystem
ADD rootfs.tar /

# Set environment variables
'''
        
        # Add environment variables
        for env_file, content in self.analysis.environment_files.items():
            if 'etc/environment' in env_file:
                for line in content.split('\n'):
                    if '=' in line and not line.strip().startswith('#'):
                        key, value = line.split('=', 1)
                        dockerfile_content += f'ENV {key.strip()}={value.strip()}\n'
        
        # Expose ports
        if self.analysis.network.exposed_ports:
            ports = ' '.join(str(p) for p in self.analysis.network.exposed_ports)
            dockerfile_content += f'\n# Exposed ports\nEXPOSE {ports}\n'
        
        # Set hostname
        if self.analysis.network.hostname:
            dockerfile_content += f'\n# Original hostname: {self.analysis.network.hostname}\n'
        
        # Add users
        dockerfile_content += '\n# Recreate users\n'
        for user in self.analysis.users:
            if user['uid'] >= 1000:
                dockerfile_content += f"RUN useradd -u {user['uid']} -d {user['home']} -s {user['shell']} {user['name']} 2>/dev/null || true\n"
        
        # Copy entrypoint
        dockerfile_content += '''
# Copy entrypoint script
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Set entrypoint
ENTRYPOINT ["/entrypoint.sh"]
'''
        
        (self.output_dir / 'Dockerfile').write_text(dockerfile_content)
    
    def _get_base_image(self) -> str:
        """Determine the best base image"""
        distro = self.analysis.distro.lower()
        version = self.analysis.distro_version
        
        if distro in ['ubuntu']:
            return f'ubuntu:{version}'
        elif distro in ['debian']:
            return f'debian:{version}'
        elif distro in ['centos']:
            return f'centos:{version}'
        elif distro in ['fedora']:
            return f'fedora:{version}'
        elif distro in ['alpine']:
            return f'alpine:{version}'
        elif distro in ['rhel', 'redhat']:
            return f'redhat/ubi8:{version}'
        else:
            return 'ubuntu:22.04'  # Default fallback
    
    def _generate_entrypoint(self):
        """Generate entrypoint script that starts services"""
        entrypoint = '''#!/bin/bash
set -e

# VM to Container Entrypoint Script
# This script attempts to replicate the VM's service startup

echo "Starting converted VM container..."

# Setup /var/run directory structure
mkdir -p /var/run /run/lock

'''
        
        # Add service startup commands
        enabled_services = [s for s in self.analysis.services if s.enabled and s.exec_start]
        
        if enabled_services:
            entrypoint += '# Start enabled services\n'
            
            # Sort by dependencies (simple topological sort)
            started = set()
            
            for service in enabled_services:
                # Skip certain system services that don't work in containers
                skip_services = ['systemd', 'dbus', 'udev', 'console', 'getty', 'network']
                if any(skip in service.name.lower() for skip in skip_services):
                    continue
                
                entrypoint += f'\n# Service: {service.name}\n'
                
                # Set working directory if specified
                if service.working_directory and service.working_directory != '/':
                    entrypoint += f'cd {service.working_directory}\n'
                
                # Set environment variables
                for key, value in service.environment.items():
                    entrypoint += f'export {key}="{value}"\n'
                
                # Start the service
                exec_cmd = service.exec_start.replace('$MAINPID', '$$')
                
                # Run in background for non-main services
                entrypoint += f'echo "Starting {service.name}..."\n'
                entrypoint += f'{exec_cmd} &\n'
                entrypoint += f'sleep 1\n'
                
                started.add(service.name)
        
        entrypoint += '''
# Keep container running
echo "All services started. Container is ready."

# If a command was passed, execute it
if [ "$#" -gt 0 ]; then
    exec "$@"
else
    # Wait for any background process
    wait -n 2>/dev/null || tail -f /dev/null
fi
'''
        
        (self.output_dir / 'entrypoint.sh').write_text(entrypoint)
    
    def _generate_compose(self):
        """Generate docker-compose.yml"""
        compose = {
            'version': '3.8',
            'services': {
                'converted-vm': {
                    'build': '.',
                    'container_name': self.analysis.network.hostname or 'converted-vm',
                    'restart': 'unless-stopped',
                }
            }
        }
        
        # Add ports
        if self.analysis.network.exposed_ports:
            compose['services']['converted-vm']['ports'] = [
                f'{p}:{p}' for p in self.analysis.network.exposed_ports
            ]
        
        # Add volumes for persistent data
        compose['services']['converted-vm']['volumes'] = [
            'vm-data:/var/lib',
            'vm-log:/var/log'
        ]
        
        compose['volumes'] = {
            'vm-data': {},
            'vm-log': {}
        }
        
        # Add network configuration
        if self.analysis.network.hostname:
            compose['services']['converted-vm']['hostname'] = self.analysis.network.hostname
        
        import yaml
        (self.output_dir / 'docker-compose.yml').write_text(
            yaml.dump(compose, default_flow_style=False)
        )
    
    def _generate_build_script(self):
        """Generate build and run scripts"""
        build_script = '''#!/bin/bash
set -e

echo "Building Docker image from converted VM..."

# Build the image
docker build -t converted-vm:latest .

echo ""
echo "Build complete! You can now run the container with:"
echo "  docker run -d --name converted-vm converted-vm:latest"
echo ""
echo "Or use docker-compose:"
echo "  docker-compose up -d"
'''
        
        build_path = self.output_dir / 'build.sh'
        build_path.write_text(build_script)
        build_path.chmod(0o755)


class FirecrackerConverter:
    """Converts VM analysis to Firecracker format"""
    
    def __init__(self, analysis: VMAnalysis, mount_point: Path, output_dir: Path):
        self.analysis = analysis
        self.mount_point = mount_point
        self.output_dir = output_dir
        
    def convert(self):
        """Generate Firecracker artifacts"""
        logger.info("Generating Firecracker conversion...")
        
        self.output_dir.mkdir(parents=True, exist_ok=True)
        
        # Create rootfs image
        self._create_rootfs_image()
        
        # Generate VM configuration
        self._generate_vm_config()
        
        # Generate startup script
        self._generate_startup_script()
        
        # Generate network setup script
        self._generate_network_script()
        
        logger.info(f"Firecracker conversion complete: {self.output_dir}")
    
    def _create_rootfs_image(self):
        """Create an ext4 rootfs image for Firecracker"""
        rootfs_path = self.output_dir / 'rootfs.ext4'
        rootfs_size = self._calculate_rootfs_size()
        
        logger.info(f"Creating rootfs image: {rootfs_path} ({rootfs_size}MB)")
        
        # Create empty file
        subprocess.run([
            'dd', 'if=/dev/zero', f'of={rootfs_path}',
            'bs=1M', f'count={rootfs_size}'
        ], check=True)
        
        # Create ext4 filesystem
        subprocess.run(['mkfs.ext4', str(rootfs_path)], check=True)
        
        # Mount and copy files
        temp_mount = Path(tempfile.mkdtemp(prefix='fc_mount_'))
        try:
            subprocess.run(['mount', '-o', 'loop', str(rootfs_path), str(temp_mount)], check=True)
            
            # Copy files excluding special directories
            subprocess.run([
                'rsync', '-a', '--delete',
                '--exclude=/proc/*',
                '--exclude=/sys/*',
                '--exclude=/dev/*',
                '--exclude=/run/*',
                '--exclude=/tmp/*',
                f'{self.mount_point}/', f'{temp_mount}/'
            ], check=True)
            
            # Create necessary directories
            for dir_name in ['proc', 'sys', 'dev', 'run', 'tmp']:
                (temp_mount / dir_name).mkdir(exist_ok=True)
            
            # Create device nodes
            self._create_device_nodes(temp_mount)
            
            # Modify init system for Firecracker
            self._prepare_init_system(temp_mount)
            
        finally:
            subprocess.run(['umount', str(temp_mount)], check=False)
            os.rmdir(temp_mount)
    
    def _calculate_rootfs_size(self) -> int:
        """Calculate required rootfs size in MB"""
        result = subprocess.run(
            ['du', '-sm', str(self.mount_point)],
            capture_output=True, text=True
        )
        if result.returncode == 0:
            size = int(result.stdout.split()[0])
            return max(size * 2, 1024)  # Double the size, minimum 1GB
        return 2048  # Default 2GB
    
    def _create_device_nodes(self, root: Path):
        """Create minimal device nodes"""
        dev_dir = root / 'dev'
        
        devices = [
            ('null', 'c', 1, 3),
            ('zero', 'c', 1, 5),
            ('random', 'c', 1, 8),
            ('urandom', 'c', 1, 9),
            ('tty', 'c', 5, 0),
            ('console', 'c', 5, 1),
        ]
        
        for name, dev_type, major, minor in devices:
            dev_path = dev_dir / name
            if not dev_path.exists():
                mode = 'c' if dev_type == 'c' else 'b'
                subprocess.run([
                    'mknod', str(dev_path), mode, str(major), str(minor)
                ], check=False)
    
    def _prepare_init_system(self, root: Path):
        """Prepare init system for Firecracker"""
        # Create a simple init script if needed
        init_script = root / 'init.sh'
        
        init_content = '''#!/bin/bash
# Firecracker init script

# Mount essential filesystems
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev

# Set hostname
'''
        if self.analysis.network.hostname:
            init_content += f'hostname {self.analysis.network.hostname}\n'
        
        init_content += '''
# Configure network
ip link set dev eth0 up
'''
        
        # Add DHCP or static IP configuration
        for iface in self.analysis.network.interfaces:
            if iface.get('dhcp'):
                init_content += 'dhclient eth0 &\n'
            elif iface.get('address'):
                init_content += f"ip addr add {iface['address']} dev eth0\n"
                if iface.get('gateway'):
                    init_content += f"ip route add default via {iface['gateway']}\n"
        
        # Start services
        init_content += '\n# Start services\n'
        for service in self.analysis.services:
            if service.enabled and service.exec_start:
                # Skip system services
                skip_services = ['systemd', 'dbus', 'udev', 'console', 'getty']
                if any(skip in service.name.lower() for skip in skip_services):
                    continue
                init_content += f'{service.exec_start} &\n'
        
        init_content += '''
# Start a shell on console
exec /bin/bash
'''
        
        init_script.write_text(init_content)
        init_script.chmod(0o755)
        
        # Create symlink to init if needed
        init_path = root / 'sbin/init'
        if not init_path.exists():
            init_path.parent.mkdir(parents=True, exist_ok=True)
            init_path.symlink_to('/init.sh')
    
    def _generate_vm_config(self):
        """Generate Firecracker VM configuration"""
        config = {
            "boot-source": {
                "kernel_image_path": "./vmlinux",
                "boot_args": "console=ttyS0 reboot=k panic=1 pci=off"
            },
            "drives": [
                {
                    "drive_id": "rootfs",
                    "path_on_host": "./rootfs.ext4",
                    "is_root_device": True,
                    "is_read_only": False
                }
            ],
            "machine-config": {
                "vcpu_count": 2,
                "mem_size_mib": 1024
            },
            "network-interfaces": [
                {
                    "iface_id": "eth0",
                    "guest_mac": "AA:FC:00:00:00:01",
                    "host_dev_name": "tap0"
                }
            ]
        }
        
        (self.output_dir / 'vm_config.json').write_text(
            json.dumps(config, indent=2)
        )
    
    def _generate_startup_script(self):
        """Generate Firecracker startup script"""
        script = '''#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# Check for kernel
if [ ! -f vmlinux ]; then
    echo "Downloading Firecracker kernel..."
    KERNEL_URL="https://s3.amazonaws.com/spec.ccfc.min/img/quickstart_guide/x86_64/kernels/vmlinux.bin"
    curl -fSL -o vmlinux "$KERNEL_URL"
fi

# Setup network tap device
./setup_network.sh

# Start Firecracker
echo "Starting Firecracker microVM..."
firecracker --api-sock /tmp/firecracker.socket --config-file vm_config.json

'''
        
        script_path = self.output_dir / 'start.sh'
        script_path.write_text(script)
        script_path.chmod(0o755)
    
    def _generate_network_script(self):
        """Generate network setup script"""
        script = '''#!/bin/bash
set -e

TAP_DEV="tap0"
TAP_IP="172.16.0.1"
MASK_SHORT="/30"

# Create tap device if it doesn't exist
if ! ip link show "$TAP_DEV" &>/dev/null; then
    sudo ip tuntap add dev "$TAP_DEV" mode tap
fi

sudo ip addr add "${TAP_IP}${MASK_SHORT}" dev "$TAP_DEV" 2>/dev/null || true
sudo ip link set dev "$TAP_DEV" up

# Enable IP forwarding
sudo sh -c "echo 1 > /proc/sys/net/ipv4/ip_forward"

# Setup NAT (optional - for internet access)
# sudo iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE
# sudo iptables -A FORWARD -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
# sudo iptables -A FORWARD -i "$TAP_DEV" -o eth0 -j ACCEPT

echo "Network setup complete: $TAP_DEV with IP $TAP_IP"
'''
        
        script_path = self.output_dir / 'setup_network.sh'
        script_path.write_text(script)
        script_path.chmod(0o755)


class VMConverter:
    """Main converter class"""
    
    def __init__(self, image_path: str, output_dir: str, output_format: OutputFormat):
        self.image_path = Path(image_path)
        self.output_dir = Path(output_dir)
        self.output_format = output_format
        
        if not self.image_path.exists():
            raise FileNotFoundError(f"Image not found: {image_path}")
    
    def convert(self):
        """Perform the conversion"""
        logger.info(f"Converting VM image: {self.image_path}")
        logger.info(f"Output format: {self.output_format.value}")
        logger.info(f"Output directory: {self.output_dir}")
        
        with VMImageHandler(str(self.image_path)) as handler:
            mount_point = handler.mount_point
            
            # Analyze the VM
            analyzer = VMAnalyzer(mount_point)
            analysis = analyzer.analyze()
            
            # Save analysis report
            self._save_analysis_report(analysis)
            
            # Convert to requested format(s)
            if self.output_format in [OutputFormat.DOCKER, OutputFormat.BOTH]:
                docker_dir = self.output_dir / 'docker'
                converter = DockerConverter(analysis, mount_point, docker_dir)
                converter.convert()
            
            if self.output_format in [OutputFormat.FIRECRACKER, OutputFormat.BOTH]:
                fc_dir = self.output_dir / 'firecracker'
                converter = FirecrackerConverter(analysis, mount_point, fc_dir)
                converter.convert()
        
        logger.info("Conversion complete!")
        self._print_summary(analysis)
    
    def _save_analysis_report(self, analysis: VMAnalysis):
        """Save the analysis as a JSON report"""
        report = {
            'distro': analysis.distro,
            'distro_version': analysis.distro_version,
            'kernel_version': analysis.kernel_version,
            'services': [
                {
                    'name': s.name,
                    'enabled': s.enabled,
                    'exec_start': s.exec_start,
                    'user': s.user,
                    'dependencies': s.dependencies
                }
                for s in analysis.services
            ],
            'network': {
                'hostname': analysis.network.hostname,
                'dns_servers': analysis.network.dns_servers,
                'interfaces': analysis.network.interfaces,
                'exposed_ports': analysis.network.exposed_ports
            },
            'users': analysis.users,
            'packages_count': len(analysis.packages),
            'cron_jobs_count': len(analysis.cron_jobs)
        }
        
        self.output_dir.mkdir(parents=True, exist_ok=True)
        (self.output_dir / 'analysis_report.json').write_text(
            json.dumps(report, indent=2)
        )
    
    def _print_summary(self, analysis: VMAnalysis):
        """Print conversion summary"""
        print("\n" + "="*60)
        print("VM CONVERSION SUMMARY")
        print("="*60)
        print(f"Distribution: {analysis.distro} {analysis.distro_version}")
        print(f"Kernel: {analysis.kernel_version}")
        print(f"Services detected: {len(analysis.services)}")
        
        enabled = [s for s in analysis.services if s.enabled]
        print(f"Enabled services: {len(enabled)}")
        for s in enabled[:10]:
            print(f"  - {s.name}")
        if len(enabled) > 10:
            print(f"  ... and {len(enabled) - 10} more")
        
        print(f"\nExposed ports: {analysis.network.exposed_ports}")
        print(f"Users: {len(analysis.users)}")
        print(f"Packages: {len(analysis.packages)}")
        print(f"Cron jobs: {len(analysis.cron_jobs)}")
        
        print("\nOutput files:")
        for f in self.output_dir.rglob('*'):
            if f.is_file():
                print(f"  - {f.relative_to(self.output_dir)}")
        print("="*60)


def main():
    parser = argparse.ArgumentParser(
        description='Convert VM images to Docker containers or Firecracker microVMs',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples:
  %(prog)s ubuntu-server.qcow2 -o ./converted -f docker
  %(prog)s centos.vmdk -o ./output -f firecracker
  %(prog)s debian.vdi -o ./result -f both

Supported input formats:
  - QCOW2 (KVM/QEMU)
  - VMDK (VMware)
  - VDI (VirtualBox)
  - RAW/IMG
        '''
    )
    
    parser.add_argument(
        'image',
        help='Path to the VM image file'
    )
    
    parser.add_argument(
        '-o', '--output',
        default='./converted',
        help='Output directory (default: ./converted)'
    )
    
    parser.add_argument(
        '-f', '--format',
        choices=['docker', 'firecracker', 'both'],
        default='docker',
        help='Output format (default: docker)'
    )
    
    parser.add_argument(
        '-v', '--verbose',
        action='store_true',
        help='Enable verbose output'
    )
    
    args = parser.parse_args()
    
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    
    # Check for required tools
    required_tools = ['qemu-img', 'qemu-nbd', 'tar', 'rsync']
    missing = []
    for tool in required_tools:
        if not shutil.which(tool):
            missing.append(tool)
    
    if missing:
        print(f"Error: Missing required tools: {', '.join(missing)}")
        print("Please install them first:")
        print("  Ubuntu/Debian: apt install qemu-utils rsync")
        print("  RHEL/CentOS: yum install qemu-img rsync")
        sys.exit(1)
    
    # Check for root privileges
    if os.geteuid() != 0:
        print("Warning: This tool requires root privileges to mount images.")
        print("Please run with sudo.")
        sys.exit(1)
    
    output_format = OutputFormat(args.format)
    
    try:
        converter = VMConverter(args.image, args.output, output_format)
        converter.convert()
    except Exception as e:
        logger.error(f"Conversion failed: {e}")
        if args.verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)


if __name__ == '__main__':
    main()
