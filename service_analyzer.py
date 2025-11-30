#!/usr/bin/env python3
"""
Advanced Service Detection and Dependency Resolution

This module provides advanced capabilities for:
- Deep service configuration analysis
- Process dependency graph building
- Port and socket detection
- Configuration file extraction
"""

import os
import re
import json
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional
import logging

logger = logging.getLogger(__name__)


@dataclass
class ProcessConfig:
    """Detailed process configuration"""
    name: str
    binary_path: str
    config_files: list = field(default_factory=list)
    data_directories: list = field(default_factory=list)
    log_files: list = field(default_factory=list)
    listen_ports: list = field(default_factory=list)
    listen_sockets: list = field(default_factory=list)
    environment: dict = field(default_factory=dict)
    depends_on: list = field(default_factory=list)
    required_by: list = field(default_factory=list)


class ServiceConfigExtractor:
    """Extracts detailed configuration for common services"""
    
    KNOWN_SERVICES = {
        'nginx': {
            'config_paths': [
                '/etc/nginx/nginx.conf',
                '/etc/nginx/conf.d/',
                '/etc/nginx/sites-enabled/'
            ],
            'data_paths': ['/var/www/', '/usr/share/nginx/html/'],
            'log_paths': ['/var/log/nginx/'],
            'port_patterns': [r'listen\s+(\d+)', r'listen\s+\[::\]:(\d+)']
        },
        'apache2': {
            'config_paths': [
                '/etc/apache2/apache2.conf',
                '/etc/apache2/sites-enabled/',
                '/etc/apache2/conf-enabled/'
            ],
            'data_paths': ['/var/www/'],
            'log_paths': ['/var/log/apache2/'],
            'port_patterns': [r'Listen\s+(\d+)', r'<VirtualHost\s+\*:(\d+)>']
        },
        'httpd': {
            'config_paths': [
                '/etc/httpd/conf/httpd.conf',
                '/etc/httpd/conf.d/'
            ],
            'data_paths': ['/var/www/'],
            'log_paths': ['/var/log/httpd/'],
            'port_patterns': [r'Listen\s+(\d+)']
        },
        'mysql': {
            'config_paths': [
                '/etc/mysql/mysql.conf.d/mysqld.cnf',
                '/etc/mysql/my.cnf',
                '/etc/my.cnf'
            ],
            'data_paths': ['/var/lib/mysql/'],
            'log_paths': ['/var/log/mysql/'],
            'port_patterns': [r'port\s*=\s*(\d+)']
        },
        'mariadb': {
            'config_paths': [
                '/etc/mysql/mariadb.conf.d/',
                '/etc/mysql/my.cnf'
            ],
            'data_paths': ['/var/lib/mysql/'],
            'log_paths': ['/var/log/mysql/'],
            'port_patterns': [r'port\s*=\s*(\d+)']
        },
        'postgresql': {
            'config_paths': [
                '/etc/postgresql/',
                '/var/lib/postgresql/'
            ],
            'data_paths': ['/var/lib/postgresql/'],
            'log_paths': ['/var/log/postgresql/'],
            'port_patterns': [r'port\s*=\s*(\d+)']
        },
        'redis': {
            'config_paths': ['/etc/redis/redis.conf', '/etc/redis.conf'],
            'data_paths': ['/var/lib/redis/'],
            'log_paths': ['/var/log/redis/'],
            'port_patterns': [r'port\s+(\d+)']
        },
        'mongodb': {
            'config_paths': ['/etc/mongod.conf', '/etc/mongodb.conf'],
            'data_paths': ['/var/lib/mongodb/', '/var/lib/mongo/'],
            'log_paths': ['/var/log/mongodb/'],
            'port_patterns': [r'port:\s*(\d+)']
        },
        'elasticsearch': {
            'config_paths': ['/etc/elasticsearch/elasticsearch.yml'],
            'data_paths': ['/var/lib/elasticsearch/'],
            'log_paths': ['/var/log/elasticsearch/'],
            'port_patterns': [r'http\.port:\s*(\d+)']
        },
        'rabbitmq': {
            'config_paths': ['/etc/rabbitmq/'],
            'data_paths': ['/var/lib/rabbitmq/'],
            'log_paths': ['/var/log/rabbitmq/'],
            'port_patterns': []
        },
        'docker': {
            'config_paths': ['/etc/docker/daemon.json'],
            'data_paths': ['/var/lib/docker/'],
            'log_paths': ['/var/log/docker/'],
            'port_patterns': []
        },
        'sshd': {
            'config_paths': ['/etc/ssh/sshd_config'],
            'data_paths': [],
            'log_paths': ['/var/log/auth.log'],
            'port_patterns': [r'Port\s+(\d+)']
        },
        'postfix': {
            'config_paths': ['/etc/postfix/main.cf', '/etc/postfix/master.cf'],
            'data_paths': ['/var/spool/postfix/'],
            'log_paths': ['/var/log/mail.log'],
            'port_patterns': []
        },
        'dovecot': {
            'config_paths': ['/etc/dovecot/dovecot.conf', '/etc/dovecot/conf.d/'],
            'data_paths': ['/var/mail/'],
            'log_paths': ['/var/log/dovecot/'],
            'port_patterns': []
        },
        'php-fpm': {
            'config_paths': ['/etc/php/', '/etc/php-fpm.d/'],
            'data_paths': [],
            'log_paths': ['/var/log/php-fpm/'],
            'port_patterns': [r'listen\s*=\s*.*:(\d+)']
        },
        'tomcat': {
            'config_paths': ['/etc/tomcat/', '/var/lib/tomcat/conf/'],
            'data_paths': ['/var/lib/tomcat/webapps/'],
            'log_paths': ['/var/log/tomcat/'],
            'port_patterns': [r'port="(\d+)"']
        },
        'jenkins': {
            'config_paths': ['/etc/default/jenkins', '/var/lib/jenkins/'],
            'data_paths': ['/var/lib/jenkins/'],
            'log_paths': ['/var/log/jenkins/'],
            'port_patterns': [r'HTTP_PORT=(\d+)']
        },
        'grafana': {
            'config_paths': ['/etc/grafana/grafana.ini'],
            'data_paths': ['/var/lib/grafana/'],
            'log_paths': ['/var/log/grafana/'],
            'port_patterns': [r'http_port\s*=\s*(\d+)']
        },
        'prometheus': {
            'config_paths': ['/etc/prometheus/prometheus.yml'],
            'data_paths': ['/var/lib/prometheus/'],
            'log_paths': [],
            'port_patterns': []
        }
    }
    
    def __init__(self, root: Path):
        self.root = root
    
    def extract_service_config(self, service_name: str) -> Optional[ProcessConfig]:
        """Extract detailed configuration for a known service"""
        # Normalize service name
        normalized = service_name.lower().replace('.service', '')
        
        # Check for known service
        for known_name, spec in self.KNOWN_SERVICES.items():
            if known_name in normalized or normalized in known_name:
                return self._extract_known_service(normalized, spec)
        
        return None
    
    def _extract_known_service(self, name: str, spec: dict) -> ProcessConfig:
        """Extract configuration for a known service type"""
        config = ProcessConfig(name=name, binary_path='')
        
        # Find config files
        for config_path in spec['config_paths']:
            full_path = self.root / config_path.lstrip('/')
            if full_path.exists():
                if full_path.is_file():
                    config.config_files.append(config_path)
                elif full_path.is_dir():
                    for f in full_path.rglob('*'):
                        if f.is_file():
                            config.config_files.append(
                                str(f.relative_to(self.root))
                            )
        
        # Find data directories
        for data_path in spec['data_paths']:
            full_path = self.root / data_path.lstrip('/')
            if full_path.exists():
                config.data_directories.append(data_path)
        
        # Find log files/directories
        for log_path in spec['log_paths']:
            full_path = self.root / log_path.lstrip('/')
            if full_path.exists():
                config.log_files.append(log_path)
        
        # Extract ports from config files
        for config_file in config.config_files:
            full_path = self.root / config_file.lstrip('/')
            if full_path.is_file():
                try:
                    content = full_path.read_text()
                    for pattern in spec.get('port_patterns', []):
                        for match in re.finditer(pattern, content, re.IGNORECASE):
                            port = int(match.group(1))
                            if port not in config.listen_ports:
                                config.listen_ports.append(port)
                except (IOError, UnicodeDecodeError):
                    pass
        
        return config
    
    def extract_all_services(self, service_names: list) -> dict:
        """Extract configurations for all given services"""
        configs = {}
        for name in service_names:
            config = self.extract_service_config(name)
            if config:
                configs[name] = config
        return configs


class DependencyResolver:
    """Resolves service dependencies and startup order"""
    
    def __init__(self, services: list):
        self.services = {s.name: s for s in services}
        self.graph = {}  # adjacency list
        self.reverse_graph = {}  # reverse dependencies
        
        self._build_graph()
    
    def _build_graph(self):
        """Build dependency graph"""
        for name, service in self.services.items():
            if name not in self.graph:
                self.graph[name] = []
            
            for dep in service.dependencies:
                # Normalize dependency name
                dep_name = dep.replace('.service', '').replace('.target', '')
                
                # Skip system targets
                if any(t in dep_name for t in ['network', 'multi-user', 'basic', 'sysinit']):
                    continue
                
                if dep_name in self.services:
                    self.graph[name].append(dep_name)
                    
                    if dep_name not in self.reverse_graph:
                        self.reverse_graph[dep_name] = []
                    self.reverse_graph[dep_name].append(name)
    
    def get_startup_order(self) -> list:
        """Get services in dependency-respecting startup order"""
        visited = set()
        order = []
        temp_visited = set()
        
        def visit(node):
            if node in temp_visited:
                return  # Cycle detected, skip
            if node in visited:
                return
            
            temp_visited.add(node)
            
            for dep in self.graph.get(node, []):
                visit(dep)
            
            temp_visited.remove(node)
            visited.add(node)
            order.append(node)
        
        for node in self.graph:
            if node not in visited:
                visit(node)
        
        return order
    
    def get_dependency_tree(self, service_name: str) -> dict:
        """Get full dependency tree for a service"""
        visited = set()
        
        def build_tree(name):
            if name in visited:
                return {'name': name, 'circular': True}
            
            visited.add(name)
            deps = []
            
            for dep in self.graph.get(name, []):
                deps.append(build_tree(dep))
            
            return {
                'name': name,
                'dependencies': deps
            }
        
        return build_tree(service_name)


class SocketDetector:
    """Detects listening sockets and ports from configuration"""
    
    def __init__(self, root: Path):
        self.root = root
    
    def detect_all_ports(self) -> dict:
        """Detect all configured ports across services"""
        ports = {}
        
        # Check systemd socket units
        socket_dirs = [
            self.root / 'etc/systemd/system',
            self.root / 'lib/systemd/system'
        ]
        
        for socket_dir in socket_dirs:
            if socket_dir.exists():
                for socket_file in socket_dir.glob('*.socket'):
                    socket_info = self._parse_socket_unit(socket_file)
                    if socket_info:
                        ports[socket_file.stem] = socket_info
        
        # Check common config files for port bindings
        port_configs = self._scan_config_files()
        ports.update(port_configs)
        
        return ports
    
    def _parse_socket_unit(self, socket_file: Path) -> Optional[dict]:
        """Parse a systemd socket unit"""
        try:
            content = socket_file.read_text()
        except (IOError, UnicodeDecodeError):
            return None
        
        socket_info = {
            'type': 'socket',
            'listen': [],
            'service': socket_file.stem
        }
        
        for line in content.split('\n'):
            if '=' in line:
                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip()
                
                if key in ['ListenStream', 'ListenDatagram']:
                    socket_info['listen'].append(value)
                elif key == 'Service':
                    socket_info['service'] = value.replace('.service', '')
        
        return socket_info if socket_info['listen'] else None
    
    def _scan_config_files(self) -> dict:
        """Scan common locations for port configurations"""
        results = {}
        
        # Patterns to search for
        patterns = [
            (r'(?:listen|port|bind)[=:\s]+(\d+)', 'generic'),
            (r'<Connector[^>]+port="(\d+)"', 'tomcat'),
            (r'server\.port[=:\s]+(\d+)', 'spring'),
        ]
        
        # Config directories to scan
        config_dirs = [
            self.root / 'etc',
            self.root / 'opt'
        ]
        
        for config_dir in config_dirs:
            if not config_dir.exists():
                continue
                
            for conf_file in config_dir.rglob('*'):
                if not conf_file.is_file():
                    continue
                if conf_file.suffix not in ['.conf', '.cfg', '.ini', '.yml', '.yaml', '.xml', '.properties']:
                    continue
                
                try:
                    content = conf_file.read_text()
                    for pattern, source in patterns:
                        for match in re.finditer(pattern, content, re.IGNORECASE):
                            port = int(match.group(1))
                            if 0 < port < 65536:
                                key = f"{conf_file.stem}:{port}"
                                results[key] = {
                                    'port': port,
                                    'source': str(conf_file.relative_to(self.root)),
                                    'type': source
                                }
                except (IOError, UnicodeDecodeError):
                    pass
        
        return results


class ConfigMigrator:
    """Helps migrate configuration files to container-friendly formats"""
    
    def __init__(self, root: Path):
        self.root = root
    
    def adapt_for_docker(self, config_file: str) -> str:
        """Adapt a configuration file for Docker environment"""
        full_path = self.root / config_file.lstrip('/')
        
        if not full_path.exists():
            return ""
        
        try:
            content = full_path.read_text()
        except (IOError, UnicodeDecodeError):
            return ""
        
        # Common adaptations
        adaptations = [
            # Change localhost to container network
            (r'127\.0\.0\.1', '0.0.0.0'),
            (r'localhost', '0.0.0.0'),
            # Disable daemon mode (for foreground execution)
            (r'daemon\s+(on|yes|true)', 'daemon off'),
            # Change log destinations
            (r'/var/log/', '/proc/1/fd/1 # '),
        ]
        
        for pattern, replacement in adaptations:
            content = re.sub(pattern, replacement, content, flags=re.IGNORECASE)
        
        return content
    
    def generate_env_file(self, service_configs: dict) -> str:
        """Generate environment file from service configurations"""
        env_lines = []
        
        for service_name, config in service_configs.items():
            env_lines.append(f"# {service_name}")
            for key, value in config.environment.items():
                env_lines.append(f"{key}={value}")
            env_lines.append("")
        
        return "\n".join(env_lines)
    
    def generate_volume_mounts(self, service_configs: dict) -> list:
        """Generate Docker volume mount specifications"""
        volumes = []
        
        for service_name, config in service_configs.items():
            # Data directories as volumes
            for data_dir in config.data_directories:
                volume_name = f"{service_name}-data"
                volumes.append({
                    'source': volume_name,
                    'target': data_dir,
                    'type': 'volume'
                })
            
            # Config files as bind mounts
            for config_file in config.config_files[:5]:  # Limit
                volumes.append({
                    'source': f'./config/{config_file}',
                    'target': f'/{config_file}',
                    'type': 'bind',
                    'read_only': True
                })
        
        return volumes


def analyze_vm_advanced(root: Path, basic_analysis) -> dict:
    """Perform advanced analysis on top of basic analysis"""
    logger.info("Performing advanced service analysis...")
    
    # Extract detailed service configs
    extractor = ServiceConfigExtractor(root)
    service_names = [s.name for s in basic_analysis.services]
    service_configs = extractor.extract_all_services(service_names)
    
    # Resolve dependencies
    resolver = DependencyResolver(basic_analysis.services)
    startup_order = resolver.get_startup_order()
    
    # Detect sockets and ports
    socket_detector = SocketDetector(root)
    detected_ports = socket_detector.detect_all_ports()
    
    return {
        'service_configs': {
            name: {
                'config_files': cfg.config_files,
                'data_directories': cfg.data_directories,
                'log_files': cfg.log_files,
                'listen_ports': cfg.listen_ports
            }
            for name, cfg in service_configs.items()
        },
        'startup_order': startup_order,
        'detected_ports': detected_ports
    }
