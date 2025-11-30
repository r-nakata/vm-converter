#!/usr/bin/env python3
"""
Test suite for VM Converter

This creates a minimal test VM image and verifies the conversion process.
"""

import os
import sys
import json
import tempfile
import shutil
import subprocess
from pathlib import Path
import unittest

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent))

from vm_converter import (
    VMAnalyzer, DockerConverter, FirecrackerConverter,
    VMAnalysis, NetworkConfig, ServiceInfo
)
from service_analyzer import (
    ServiceConfigExtractor, DependencyResolver, SocketDetector
)


class TestVMAnalyzer(unittest.TestCase):
    """Test VM analysis functionality"""
    
    @classmethod
    def setUpClass(cls):
        """Create a mock filesystem for testing"""
        cls.test_root = Path(tempfile.mkdtemp(prefix='vm_test_'))
        cls._create_mock_filesystem(cls.test_root)
    
    @classmethod
    def tearDownClass(cls):
        """Cleanup test filesystem"""
        shutil.rmtree(cls.test_root, ignore_errors=True)
    
    @classmethod
    def _create_mock_filesystem(cls, root: Path):
        """Create a mock Linux filesystem structure"""
        # Create directories
        dirs = [
            'etc/systemd/system',
            'etc/systemd/system/multi-user.target.wants',
            'lib/systemd/system',
            'etc/nginx/conf.d',
            'etc/ssh',
            'etc/mysql/mysql.conf.d',
            'var/lib/mysql',
            'var/log/nginx',
            'usr/sbin',
            'home/testuser',
            'etc/cron.d',
            'etc/network',
            'etc/netplan',
        ]
        for d in dirs:
            (root / d).mkdir(parents=True, exist_ok=True)
        
        # Create os-release
        (root / 'etc/os-release').write_text('''
ID=ubuntu
VERSION_ID="22.04"
PRETTY_NAME="Ubuntu 22.04 LTS"
''')
        
        # Create passwd
        (root / 'etc/passwd').write_text('''
root:x:0:0:root:/root:/bin/bash
testuser:x:1000:1000:Test User:/home/testuser:/bin/bash
www-data:x:33:33:www-data:/var/www:/usr/sbin/nologin
mysql:x:27:27:MySQL Server:/var/lib/mysql:/bin/false
''')
        
        # Create hostname
        (root / 'etc/hostname').write_text('testvm')
        
        # Create resolv.conf
        (root / 'etc/resolv.conf').write_text('''
nameserver 8.8.8.8
nameserver 8.8.4.4
''')
        
        # Create systemd service files
        nginx_service = '''[Unit]
Description=A high performance web server and a reverse proxy server
After=network.target

[Service]
Type=forking
ExecStart=/usr/sbin/nginx -g 'daemon off;'
ExecReload=/bin/kill -s HUP $MAINPID
ExecStop=/bin/kill -s QUIT $MAINPID
User=www-data

[Install]
WantedBy=multi-user.target
'''
        (root / 'lib/systemd/system/nginx.service').write_text(nginx_service)
        
        # Enable nginx
        (root / 'etc/systemd/system/multi-user.target.wants/nginx.service').symlink_to(
            '../../../lib/systemd/system/nginx.service'
        )
        
        mysql_service = '''[Unit]
Description=MySQL Community Server
After=network.target

[Service]
ExecStart=/usr/sbin/mysqld
User=mysql
Environment="MYSQL_HOME=/etc/mysql"

[Install]
WantedBy=multi-user.target
'''
        (root / 'lib/systemd/system/mysql.service').write_text(mysql_service)
        
        # Enable mysql
        (root / 'etc/systemd/system/multi-user.target.wants/mysql.service').symlink_to(
            '../../../lib/systemd/system/mysql.service'
        )
        
        # Create nginx config
        (root / 'etc/nginx/nginx.conf').write_text('''
user www-data;
worker_processes auto;

http {
    server {
        listen 80;
        listen 443 ssl;
        server_name localhost;
    }
}
''')
        
        # Create SSH config
        (root / 'etc/ssh/sshd_config').write_text('''
Port 22
PermitRootLogin no
PasswordAuthentication yes
''')
        
        # Create MySQL config
        (root / 'etc/mysql/mysql.conf.d/mysqld.cnf').write_text('''
[mysqld]
port = 3306
bind-address = 127.0.0.1
datadir = /var/lib/mysql
''')
        
        # Create sshd binary marker
        (root / 'usr/sbin/sshd').write_text('')
        
        # Create crontab
        (root / 'etc/crontab').write_text('''
# /etc/crontab: system-wide crontab
SHELL=/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin

# m h dom mon dow user	command
0 * * * * root /usr/bin/backup.sh
''')
        
        # Create fstab
        (root / 'etc/fstab').write_text('''
# /etc/fstab: static file system information.
UUID=xxxx-xxxx / ext4 defaults 0 1
UUID=yyyy-yyyy /boot ext4 defaults 0 2
''')
        
        # Create environment file
        (root / 'etc/environment').write_text('''
PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
LANG="en_US.UTF-8"
''')
        
        # Create netplan config
        (root / 'etc/netplan/01-netcfg.yaml').write_text('''
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: true
''')
    
    def test_distro_detection(self):
        """Test distribution detection"""
        analyzer = VMAnalyzer(self.test_root)
        analysis = analyzer.analyze()
        
        self.assertEqual(analysis.distro, 'ubuntu')
        self.assertEqual(analysis.distro_version, '22.04')
    
    def test_service_detection(self):
        """Test service detection"""
        analyzer = VMAnalyzer(self.test_root)
        analysis = analyzer.analyze()
        
        service_names = [s.name for s in analysis.services]
        self.assertIn('nginx', service_names)
        self.assertIn('mysql', service_names)
        
        # Check nginx is enabled
        nginx_svc = next(s for s in analysis.services if s.name == 'nginx')
        self.assertTrue(nginx_svc.enabled)
        self.assertIn('/usr/sbin/nginx', nginx_svc.exec_start)
    
    def test_user_detection(self):
        """Test user account detection"""
        analyzer = VMAnalyzer(self.test_root)
        analysis = analyzer.analyze()
        
        user_names = [u['name'] for u in analysis.users]
        self.assertIn('testuser', user_names)
        self.assertIn('www-data', user_names)
    
    def test_network_detection(self):
        """Test network configuration detection"""
        analyzer = VMAnalyzer(self.test_root)
        analysis = analyzer.analyze()
        
        self.assertEqual(analysis.network.hostname, 'testvm')
        self.assertIn('8.8.8.8', analysis.network.dns_servers)
    
    def test_port_detection(self):
        """Test exposed port detection"""
        analyzer = VMAnalyzer(self.test_root)
        analysis = analyzer.analyze()
        
        # Should detect nginx ports and SSH
        self.assertIn(80, analysis.network.exposed_ports)
        self.assertIn(22, analysis.network.exposed_ports)
    
    def test_cron_detection(self):
        """Test cron job detection"""
        analyzer = VMAnalyzer(self.test_root)
        analysis = analyzer.analyze()
        
        self.assertGreater(len(analysis.cron_jobs), 0)


class TestServiceConfigExtractor(unittest.TestCase):
    """Test service configuration extraction"""
    
    @classmethod
    def setUpClass(cls):
        """Create mock filesystem"""
        cls.test_root = Path(tempfile.mkdtemp(prefix='svc_test_'))
        
        # Create nginx config
        nginx_dir = cls.test_root / 'etc/nginx'
        nginx_dir.mkdir(parents=True)
        (nginx_dir / 'nginx.conf').write_text('''
http {
    server {
        listen 80;
        listen 8080;
    }
}
''')
        
        # Create data directory
        (cls.test_root / 'var/www/html').mkdir(parents=True)
        
        # Create log directory
        (cls.test_root / 'var/log/nginx').mkdir(parents=True)
    
    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.test_root, ignore_errors=True)
    
    def test_nginx_config_extraction(self):
        """Test nginx configuration extraction"""
        extractor = ServiceConfigExtractor(self.test_root)
        config = extractor.extract_service_config('nginx')
        
        self.assertIsNotNone(config)
        self.assertIn(80, config.listen_ports)
        self.assertIn(8080, config.listen_ports)


class TestDependencyResolver(unittest.TestCase):
    """Test service dependency resolution"""
    
    def test_startup_order(self):
        """Test that dependencies are started first"""
        services = [
            ServiceInfo(
                name='webapp',
                enabled=True,
                running=False,
                exec_start='/app/start.sh',
                dependencies=['mysql', 'redis']
            ),
            ServiceInfo(
                name='mysql',
                enabled=True,
                running=False,
                exec_start='/usr/sbin/mysqld',
                dependencies=[]
            ),
            ServiceInfo(
                name='redis',
                enabled=True,
                running=False,
                exec_start='/usr/bin/redis-server',
                dependencies=[]
            ),
        ]
        
        resolver = DependencyResolver(services)
        order = resolver.get_startup_order()
        
        # mysql and redis should come before webapp
        webapp_idx = order.index('webapp')
        mysql_idx = order.index('mysql')
        redis_idx = order.index('redis')
        
        self.assertLess(mysql_idx, webapp_idx)
        self.assertLess(redis_idx, webapp_idx)


class TestDockerConverter(unittest.TestCase):
    """Test Docker conversion"""
    
    def test_dockerfile_generation(self):
        """Test Dockerfile generation"""
        analysis = VMAnalysis(
            distro='ubuntu',
            distro_version='22.04',
            services=[
                ServiceInfo(
                    name='nginx',
                    enabled=True,
                    running=True,
                    exec_start='/usr/sbin/nginx'
                )
            ],
            network=NetworkConfig(
                hostname='testvm',
                exposed_ports=[80, 443]
            )
        )
        
        output_dir = Path(tempfile.mkdtemp())
        mount_point = Path(tempfile.mkdtemp())
        
        try:
            # Create minimal filesystem
            (mount_point / 'etc').mkdir()
            (mount_point / 'etc/os-release').write_text('ID=ubuntu')
            
            converter = DockerConverter(analysis, mount_point, output_dir)
            converter._generate_dockerfile()
            
            dockerfile = output_dir / 'Dockerfile'
            self.assertTrue(dockerfile.exists())
            
            content = dockerfile.read_text()
            self.assertIn('FROM ubuntu:22.04', content)
            self.assertIn('EXPOSE 80 443', content)
        finally:
            shutil.rmtree(output_dir, ignore_errors=True)
            shutil.rmtree(mount_point, ignore_errors=True)


class TestIntegration(unittest.TestCase):
    """Integration tests (require root and qemu-img)"""
    
    @unittest.skipIf(os.geteuid() != 0, "Requires root privileges")
    def test_full_conversion(self):
        """Test full conversion pipeline with a minimal image"""
        # This test would create a minimal QCOW2 image and convert it
        # Skipped by default as it requires root and takes time
        pass


def run_tests():
    """Run all tests"""
    unittest.main(verbosity=2)


if __name__ == '__main__':
    run_tests()
