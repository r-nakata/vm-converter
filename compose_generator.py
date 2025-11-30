#!/usr/bin/env python3
"""
Docker Compose Generator for Multi-Service VMs

This module generates optimized Docker Compose configurations
for VMs with multiple interconnected services.
"""

import os
import json
from pathlib import Path
from dataclasses import dataclass
from typing import Optional
import yaml
import logging

logger = logging.getLogger(__name__)


@dataclass
class ComposeService:
    """Docker Compose service definition"""
    name: str
    image: str
    build: Optional[dict] = None
    command: Optional[str] = None
    ports: list = None
    volumes: list = None
    environment: dict = None
    depends_on: list = None
    networks: list = None
    restart: str = "unless-stopped"
    healthcheck: dict = None
    
    def __post_init__(self):
        if self.ports is None:
            self.ports = []
        if self.volumes is None:
            self.volumes = []
        if self.environment is None:
            self.environment = {}
        if self.depends_on is None:
            self.depends_on = []
        if self.networks is None:
            self.networks = []


class MultiServiceComposeGenerator:
    """Generates Docker Compose for multi-service setups"""
    
    def __init__(self, analysis, advanced_analysis: dict, output_dir: Path):
        self.analysis = analysis
        self.advanced = advanced_analysis
        self.output_dir = output_dir
        self.services = {}
        self.volumes = {}
        self.networks = {'app-network': {'driver': 'bridge'}}
    
    def generate(self) -> dict:
        """Generate complete Docker Compose configuration"""
        logger.info("Generating multi-service Docker Compose...")
        
        # Determine conversion strategy
        strategy = self._determine_strategy()
        
        if strategy == 'single-container':
            return self._generate_single_container()
        elif strategy == 'multi-container':
            return self._generate_multi_container()
        else:
            return self._generate_hybrid()
    
    def _determine_strategy(self) -> str:
        """Determine the best conversion strategy"""
        enabled_services = [s for s in self.analysis.services if s.enabled]
        
        # Count major services
        major_services = []
        minor_services = []
        
        for service in enabled_services:
            if self._is_major_service(service.name):
                major_services.append(service)
            else:
                minor_services.append(service)
        
        logger.info(f"Major services: {len(major_services)}, Minor: {len(minor_services)}")
        
        if len(major_services) <= 1:
            return 'single-container'
        elif len(major_services) <= 5:
            return 'multi-container'
        else:
            return 'hybrid'
    
    def _is_major_service(self, name: str) -> bool:
        """Check if a service is a major application service"""
        major_patterns = [
            'nginx', 'apache', 'httpd',
            'mysql', 'mariadb', 'postgresql', 'postgres', 'mongodb', 'redis',
            'php-fpm', 'tomcat', 'gunicorn', 'uwsgi',
            'elasticsearch', 'rabbitmq', 'kafka',
            'jenkins', 'gitlab', 'grafana', 'prometheus'
        ]
        name_lower = name.lower()
        return any(p in name_lower for p in major_patterns)
    
    def _generate_single_container(self) -> dict:
        """Generate single-container approach (supervisord)"""
        compose = {
            'version': '3.8',
            'services': {
                'app': {
                    'build': '.',
                    'container_name': self.analysis.network.hostname or 'converted-app',
                    'restart': 'unless-stopped',
                    'networks': ['app-network']
                }
            },
            'networks': self.networks,
            'volumes': {}
        }
        
        # Add ports
        if self.analysis.network.exposed_ports:
            compose['services']['app']['ports'] = [
                f'{p}:{p}' for p in self.analysis.network.exposed_ports
            ]
        
        # Add volumes for data persistence
        compose['services']['app']['volumes'] = [
            'app-data:/var/lib',
            'app-log:/var/log'
        ]
        compose['volumes'] = {
            'app-data': {},
            'app-log': {}
        }
        
        # Generate supervisord config
        self._generate_supervisord_config()
        
        return compose
    
    def _generate_multi_container(self) -> dict:
        """Generate multi-container approach (separate services)"""
        compose = {
            'version': '3.8',
            'services': {},
            'networks': self.networks,
            'volumes': {}
        }
        
        enabled_services = [s for s in self.analysis.services if s.enabled]
        startup_order = self.advanced.get('startup_order', [])
        service_configs = self.advanced.get('service_configs', {})
        
        # Process services in startup order
        processed = set()
        for service_name in startup_order:
            service = next((s for s in enabled_services if s.name == service_name), None)
            if service and self._is_major_service(service.name):
                svc_compose = self._create_service_definition(
                    service, service_configs.get(service_name, {})
                )
                if svc_compose:
                    compose['services'][service_name] = svc_compose
                    processed.add(service_name)
        
        # Add remaining major services
        for service in enabled_services:
            if service.name not in processed and self._is_major_service(service.name):
                svc_compose = self._create_service_definition(
                    service, service_configs.get(service.name, {})
                )
                if svc_compose:
                    compose['services'][service.name] = svc_compose
        
        # Collect volumes
        for svc_name, svc_config in compose['services'].items():
            for vol in svc_config.get('volumes', []):
                if ':' in vol and not vol.startswith('.'):
                    vol_name = vol.split(':')[0]
                    compose['volumes'][vol_name] = {}
        
        return compose
    
    def _generate_hybrid(self) -> dict:
        """Generate hybrid approach (grouped services)"""
        compose = {
            'version': '3.8',
            'services': {},
            'networks': self.networks,
            'volumes': {}
        }
        
        enabled_services = [s for s in self.analysis.services if s.enabled]
        
        # Group services by type
        groups = {
            'web': [],
            'database': [],
            'cache': [],
            'queue': [],
            'app': []
        }
        
        for service in enabled_services:
            name_lower = service.name.lower()
            if any(p in name_lower for p in ['nginx', 'apache', 'httpd']):
                groups['web'].append(service)
            elif any(p in name_lower for p in ['mysql', 'mariadb', 'postgresql', 'postgres', 'mongodb']):
                groups['database'].append(service)
            elif any(p in name_lower for p in ['redis', 'memcached']):
                groups['cache'].append(service)
            elif any(p in name_lower for p in ['rabbitmq', 'kafka']):
                groups['queue'].append(service)
            elif self._is_major_service(service.name):
                groups['app'].append(service)
        
        # Create grouped containers
        for group_name, services in groups.items():
            if not services:
                continue
            
            if len(services) == 1:
                # Single service in group
                service = services[0]
                svc_compose = self._create_service_definition(service, {})
                if svc_compose:
                    compose['services'][service.name] = svc_compose
            else:
                # Multiple services - combine into one container
                compose['services'][group_name] = self._create_group_container(
                    group_name, services
                )
        
        return compose
    
    def _create_service_definition(self, service, config: dict) -> Optional[dict]:
        """Create Docker Compose service definition"""
        # Try to find an official image
        image = self._find_official_image(service.name)
        
        if image:
            # Use official image
            svc = {
                'image': image,
                'container_name': service.name,
                'restart': 'unless-stopped',
                'networks': ['app-network']
            }
            
            # Add ports
            ports = config.get('listen_ports', [])
            if ports:
                svc['ports'] = [f'{p}:{p}' for p in ports]
            
            # Add volumes
            volumes = []
            for data_dir in config.get('data_directories', []):
                vol_name = f"{service.name}-data"
                volumes.append(f'{vol_name}:{data_dir}')
            
            for config_file in config.get('config_files', [])[:3]:
                volumes.append(f'./config/{service.name}/{Path(config_file).name}:/{config_file}:ro')
            
            if volumes:
                svc['volumes'] = volumes
            
            # Add environment
            if service.environment:
                svc['environment'] = service.environment
            
            # Add healthcheck
            healthcheck = self._get_healthcheck(service.name)
            if healthcheck:
                svc['healthcheck'] = healthcheck
            
            # Add dependencies
            deps = [d for d in service.dependencies 
                   if d in [s.name for s in self.analysis.services if s.enabled]]
            if deps:
                svc['depends_on'] = deps
            
            return svc
        else:
            # Build from extracted filesystem
            return {
                'build': {
                    'context': '.',
                    'dockerfile': f'Dockerfile.{service.name}'
                },
                'container_name': service.name,
                'restart': 'unless-stopped',
                'networks': ['app-network'],
                'command': service.exec_start
            }
    
    def _find_official_image(self, service_name: str) -> Optional[str]:
        """Find official Docker image for a service"""
        image_map = {
            'nginx': 'nginx:latest',
            'apache2': 'httpd:latest',
            'httpd': 'httpd:latest',
            'mysql': 'mysql:8',
            'mariadb': 'mariadb:latest',
            'postgresql': 'postgres:latest',
            'postgres': 'postgres:latest',
            'mongodb': 'mongo:latest',
            'mongod': 'mongo:latest',
            'redis': 'redis:latest',
            'redis-server': 'redis:latest',
            'elasticsearch': 'elasticsearch:8.11.0',
            'rabbitmq': 'rabbitmq:3-management',
            'memcached': 'memcached:latest',
            'jenkins': 'jenkins/jenkins:lts',
            'grafana': 'grafana/grafana:latest',
            'prometheus': 'prom/prometheus:latest'
        }
        
        name_lower = service_name.lower()
        for key, image in image_map.items():
            if key in name_lower:
                return image
        
        return None
    
    def _get_healthcheck(self, service_name: str) -> Optional[dict]:
        """Get appropriate healthcheck for a service"""
        healthchecks = {
            'nginx': {
                'test': ['CMD', 'curl', '-f', 'http://localhost/'],
                'interval': '30s',
                'timeout': '10s',
                'retries': 3
            },
            'mysql': {
                'test': ['CMD', 'mysqladmin', 'ping', '-h', 'localhost'],
                'interval': '30s',
                'timeout': '10s',
                'retries': 3
            },
            'postgresql': {
                'test': ['CMD-SHELL', 'pg_isready -U postgres'],
                'interval': '30s',
                'timeout': '10s',
                'retries': 3
            },
            'redis': {
                'test': ['CMD', 'redis-cli', 'ping'],
                'interval': '30s',
                'timeout': '10s',
                'retries': 3
            },
            'mongodb': {
                'test': ['CMD', 'mongosh', '--eval', "db.adminCommand('ping')"],
                'interval': '30s',
                'timeout': '10s',
                'retries': 3
            }
        }
        
        name_lower = service_name.lower()
        for key, check in healthchecks.items():
            if key in name_lower:
                return check
        
        return None
    
    def _create_group_container(self, group_name: str, services: list) -> dict:
        """Create a container definition for grouped services"""
        return {
            'build': {
                'context': '.',
                'dockerfile': f'Dockerfile.{group_name}'
            },
            'container_name': group_name,
            'restart': 'unless-stopped',
            'networks': ['app-network'],
            'volumes': [f'{group_name}-data:/var/lib']
        }
    
    def _generate_supervisord_config(self):
        """Generate supervisord configuration for single-container approach"""
        config = """[supervisord]
nodaemon=true
user=root
logfile=/var/log/supervisor/supervisord.log
pidfile=/var/run/supervisord.pid

"""
        
        enabled_services = [s for s in self.analysis.services if s.enabled]
        
        for service in enabled_services:
            if not service.exec_start:
                continue
            
            # Skip system services
            skip = ['systemd', 'dbus', 'udev', 'getty', 'console']
            if any(s in service.name.lower() for s in skip):
                continue
            
            config += f"""[program:{service.name}]
command={service.exec_start}
directory={service.working_directory}
autostart=true
autorestart=true
user={service.user}
stdout_logfile=/var/log/supervisor/{service.name}.log
stderr_logfile=/var/log/supervisor/{service.name}.err

"""
        
        supervisord_dir = self.output_dir / 'supervisord'
        supervisord_dir.mkdir(parents=True, exist_ok=True)
        (supervisord_dir / 'supervisord.conf').write_text(config)
    
    def save(self, compose: dict):
        """Save Docker Compose configuration"""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        
        # Save docker-compose.yml
        compose_path = self.output_dir / 'docker-compose.yml'
        compose_path.write_text(yaml.dump(compose, default_flow_style=False, sort_keys=False))
        
        # Save .env file template
        env_content = """# Docker Compose Environment Variables
# Uncomment and modify as needed

# Database passwords
# MYSQL_ROOT_PASSWORD=changeme
# POSTGRES_PASSWORD=changeme

# Application settings
# APP_ENV=production
# APP_DEBUG=false

"""
        (self.output_dir / '.env.example').write_text(env_content)
        
        logger.info(f"Saved Docker Compose configuration to {compose_path}")


def generate_compose_from_analysis(analysis, advanced_analysis: dict, output_dir: Path) -> dict:
    """Convenience function to generate Docker Compose"""
    generator = MultiServiceComposeGenerator(analysis, advanced_analysis, output_dir)
    compose = generator.generate()
    generator.save(compose)
    return compose
